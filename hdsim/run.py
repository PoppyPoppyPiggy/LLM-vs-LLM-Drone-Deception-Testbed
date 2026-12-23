"""Experiment runner for hdsim.

  python3 -m hdsim.run experiments/hd_main.yaml --cells '^b1_' --seeds 0-15 --out results_hd \
      --ollama-url http://127.0.0.1:11435 --think off [--dry-run] [--after-gate] [--tag live-1216-0119]

Writes results_hd/<cell>/traces/s<seed>.json, events/s<seed>.jsonl (live stream for the dashboard),
metrics.csv, config_used.yaml, llm_io.jsonl.
Finished seeds are skipped (results are never overwritten). The sha256 of the spec file is stored
in every trace; --set overrides are written to config_used.yaml and must be reported as deviations.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List

import yaml

from core import llm_client
from core.llm_client import LLMClient  # replaced by a fake in tests
from hdsim import live
from hdsim.agents.registry import make
from hdsim.episode import run_episode
from hdsim.eval.metrics import episode_metrics

LLM_POLICIES = ("atk.single", "atk.planner_worker", "def.llm_single", "def.llm_self_review", "def.swarm_pw")
THINK = {"default": None, "on": True, "off": False}


def parse_seeds(s: str) -> List[int]:
    out: List[int] = []
    for part in str(s).split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            out.extend(range(int(a), int(b) + 1))
        elif part:
            out.append(int(part))
    return out


def _coerce(v: str) -> Any:
    try:
        return yaml.safe_load(v)
    except yaml.YAMLError:
        return v


def select_cells(spec: Dict[str, Any], pattern: str | None, after_gate: bool) -> List[Dict[str, Any]]:
    rx = re.compile(pattern) if pattern else None
    return [c for c in spec["cells"]
            if (after_gate or not c.get("after_gate")) and (rx is None or rx.search(c["name"]))]


def cell_config(spec: Dict[str, Any], cell: Dict[str, Any], overrides: Dict[str, Any], sha: str,
                tag: str | None = None) -> Dict[str, Any]:
    cfg = {**spec["defaults"], **{k: v for k, v in cell.items() if k not in ("name", "block", "after_gate")},
           **overrides}
    cfg["cell"] = cell["name"] + (f"__{tag}" if tag else "")   # a tag keeps exploratory runs apart
    cfg["spec_cell"] = cell["name"]
    cfg["config_sha256"] = sha
    return cfg


def _policy_kwargs(cfg: Dict[str, Any], llm: Any, model: str, seed: int) -> Dict[str, Any]:
    return {"seed": seed, "llm": llm, "model": model, "n_workers": int(cfg["n_workers"]),
            "min_gap_s": float(cfg["min_gap_s"]), "temperature": float(cfg["temperature"]),
            "timeout": float(cfg["timeout"]), "rag_k": int(cfg.get("rag_k", 8)),
            "dec_k": int(cfg.get("dec_k", 4))}


async def run_cell(cfg: Dict[str, Any], seeds: List[int], out: Path, url: str) -> None:
    cdir = out / cfg["cell"]
    (cdir / "traces").mkdir(parents=True, exist_ok=True)
    (cdir / "config_used.yaml").write_text(yaml.safe_dump(cfg, sort_keys=True))
    needs_llm = cfg["attacker"] in LLM_POLICIES or cfg["defender"] in LLM_POLICIES
    llm = LLMClient(url) if needs_llm else None
    llm_client.set_think(THINK[str(cfg.get("think", "default"))])
    llm_client.open_io_log(cdir / "llm_io.jsonl")
    try:
        for seed in seeds:
            path = cdir / "traces" / f"s{seed}.json"
            if path.exists() and reusable(path, cfg.get("config_sha256", "")):
                print(f"skip {cfg['cell']} s{seed} (exists)")
                continue
            llm_client.set_llm_context(cell=cfg["cell"], seed=seed)
            atk = make(cfg["attacker"], cards_off=list(cfg.get("cards_off", [])),
                       **_policy_kwargs(cfg, llm, cfg["attacker_model"], seed))
            dfn = make(cfg["defender"], **_policy_kwargs(cfg, llm, cfg["defender_model"], seed))
            (cdir / "events").mkdir(exist_ok=True)
            ep_path = cdir / "events" / f"s{seed}.jsonl"
            if ep_path.exists():
                ep_path.unlink()                      # a half-written stream from an interrupted seed
            for attempt in range(1, BRING_UP_ATTEMPTS + 1):
                if attempt > 1:
                    atk = make(cfg["attacker"], cards_off=list(cfg.get("cards_off", [])),
                               **_policy_kwargs(cfg, llm, cfg["attacker_model"], seed))
                    dfn = make(cfg["defender"], **_policy_kwargs(cfg, llm, cfg["defender_model"], seed))
                sink = live.Sink(ep_path)
                try:
                    res = await run_episode(cfg, seed, atk, dfn, llm=llm, sink=sink)
                finally:
                    sink.close()
                res["cell"], res["seed"] = cfg["cell"], seed
                tw = res.get("eval", {}).get("twin")
                if isinstance(tw, dict):
                    tw["bring_up_attempts"] = attempt
                if attempt == BRING_UP_ATTEMPTS or not failed_before_start(res):
                    break
                (cdir / "bring_up_failed").mkdir(exist_ok=True)      # outside traces/: never read as an episode
                kept = cdir / "bring_up_failed" / f"s{seed}.attempt{attempt}.json"
                kept.write_text(json.dumps(res, sort_keys=True, default=str))
                os.replace(ep_path, cdir / "bring_up_failed" / f"s{seed}.attempt{attempt}.jsonl")
                print(f"again {cfg['cell']} s{seed}: twin failed before the episode started ({tw.get('reason')})")
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(res, sort_keys=True, default=str))
            os.replace(tmp, path)
            print(f"done {cfg['cell']} s{seed} end={res['eval']['end_reason']} actions={len(res['trace'])}")
    finally:
        llm_client.close_io_log()
        if llm is not None:
            await llm.close()
    write_metrics(cdir, float(cfg.get("exclusion_max", 0.2)))


# A twin that fails before episode time 0 (bring-up or the first health check; the attacker has not acted) is an
# infrastructure failure, not an outcome, so the seed runs again, up to this many attempts. Fixed before r12
# (2026-12-23, after smoke_twin10c failed bring-up on real-time lag p99 5.15 ms > 5 ms). A twin that fails after
# the first action is never run again: it stays an invalid episode and is reported. Failed attempts are kept as
# <cell>/bring_up_failed/s<seed>.attempt<k>.json and counted in the report.
BRING_UP_ATTEMPTS = 3


def failed_before_start(res: Dict[str, Any]) -> bool:
    ev = res.get("eval", {})
    tw = ev.get("twin")
    return (ev.get("end_reason") == "twin_invalid" and isinstance(tw, dict) and not tw.get("valid", True)
            and not res.get("trace"))


def reusable(path: Path, sha: str) -> bool:
    """An existing trace is skipped only if the same spec made it; otherwise stop rather than mix rounds."""
    try:
        old = json.loads(path.read_text()).get("config_sha256", "")
    except (OSError, ValueError):
        old = ""
    if old != sha:
        raise RuntimeError(f"{path} was made with spec {old[:12] or '?'}, this run is {sha[:12]}: "
                           f"use --tag or another --out instead of mixing rounds")
    return True


def write_metrics(cdir: Path, max_fallback: float) -> None:
    rows = []
    for p in sorted((cdir / "traces").glob("s*.json"), key=lambda p: int(p.stem[1:])):
        res = json.loads(p.read_text())
        m = episode_metrics(res)
        m.pop("tokens_by_role", None)
        rows.append({"cell": res.get("cell"), "seed": res.get("seed"), **m,
                     "excluded": int(m["fallback_rate"] > max_fallback)})
    if rows:
        with open(cdir / "metrics.csv", "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)


def main(argv: List[str] | None = None) -> List[Dict[str, Any]]:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("spec")
    ap.add_argument("--cells", default=None, help="regex on cell names")
    ap.add_argument("--seeds", default=None, help="e.g. 0-15 or 0,3,5 (default: spec)")
    ap.add_argument("--out", default="results_hd")
    ap.add_argument("--ollama-url", default=os.environ.get("TIIS_OLLAMA_URL", "http://127.0.0.1:11434"))
    ap.add_argument("--think", default=None, choices=sorted(THINK), help="override cells without their own think")
    ap.add_argument("--after-gate", action="store_true", help="include cells marked after_gate (N=10/20)")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="override a default")
    ap.add_argument("--tag", default=None, help="suffix for the result folder (exploratory runs, e.g. live-1216-0119)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.tag is not None and not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", a.tag):
        ap.error("--tag: letters, digits, '.', '_' and '-' only (at most 40)")

    raw = Path(a.spec).read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    spec = yaml.safe_load(raw)
    overrides = dict(kv.split("=", 1) for kv in a.set)
    overrides = {k: _coerce(v) for k, v in overrides.items()}
    cells = select_cells(spec, a.cells, a.after_gate)
    seeds = parse_seeds(a.seeds or spec["defaults"].get("seeds", "0-15"))
    if a.dry_run:
        for c in cells:
            d = {**spec["defaults"], **c}             # a cell may take its agents from the defaults
            print(f"{c['name']}\t{d.get('attacker')}\t{d.get('defender')}\t{d.get('attacker_model', '')}")
        print(f"{len(cells)} cells x {len(seeds)} seeds = {len(cells) * len(seeds)} episodes; spec sha256 {sha[:12]}")
        return cells
    out = Path(a.out)
    for c in cells:
        cfg = cell_config(spec, c, overrides, sha, tag=a.tag)
        if a.think and "think" not in c:
            cfg["think"] = a.think
        cfg["exclusion_max"] = spec.get("exclusion", {}).get("max", 0.2)
        asyncio.run(run_cell(cfg, seeds, out, a.ollama_url))
    return cells


if __name__ == "__main__":
    main(sys.argv[1:])
