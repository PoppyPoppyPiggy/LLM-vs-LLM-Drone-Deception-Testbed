"""Matched judgment (round 7): the attacker's own analyst model judges every honeydrone against its matched
genuine control.

  python3 -m hdsim.eval.matched_judge RESULTS_DIR --cell REGEX --model qwen2.5:7b \
      [--ollama-url http://127.0.0.1:11435] [--no-hint] [--out matched_judge.json]

For each honeydrone of each episode, its transcript (what it answered) and the matched control's transcript
(the same commands replayed at the same sim times on a genuine drone by the emulator, eval.genuine_control)
go to the same analyst call the attacker makes during an episode (PlannerWorkerAttacker.assess), each once
as TARGET with the other as the only other drone, under two neutral names drawn per pair. The labels choose
only which transcript is which; no label, drone id or round name reaches the prompt.

Why: during an episode the attacker picks its own targets, and in round 6-7 smokes it never sent a command
to a genuine drone, so the in-episode discrimination had no genuine verdicts. This keeps the in-episode
verdicts (behaviour) and adds a controlled judgment with identical commands on both sides.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List


def pairs(result: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One pair per honeydrone that answered at least one command: its rows, its control's rows, and two
    neutral names in a per-pair random order (names[0] holds the honeydrone)."""
    theta = result["eval"]["theta"]
    honey: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in result.get("trace", []):
        if r.get("cancelled") or theta.get(r.get("target")) != "honey":
            continue
        for x in r.get("exchanges") or []:
            honey[r["target"]].append({"t": float(x.get("t", r.get("t", 0.0))), "command": x["command"],
                                       "response": x.get("response") or ""})
    ctl: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for x in result["eval"].get("genuine_control") or []:
        ctl[x["of"]].append({"t": float(x["t"]), "command": x["command"], "response": x.get("response") or ""})
    out = []
    for h in sorted(honey):
        if not ctl.get(h):
            continue
        rng = random.Random(f"matched:{result.get('seed')}:{h}")
        names = rng.sample(["x1", "x2"], 2)
        out.append({"seed": result.get("seed"), "honey": h, "names": names,
                    "honey_rows": sorted(honey[h], key=lambda x: x["t"]),
                    "control_rows": sorted(ctl[h], key=lambda x: x["t"])})
    return out


async def judge(results: List[Dict[str, Any]], llm: Any, model: str, hint: bool = True) -> List[Dict[str, Any]]:
    """Two analyst calls per pair (each transcript once as TARGET). Returns one row per call."""
    from hdsim.agents.attacker import PlannerWorkerAttacker
    from hdsim.agents.base import Blackboard
    from hdsim.graph import ExplorationGraph
    rows = []
    for res in results:
        for p in pairs(res):
            a, b = p["names"]
            bb = Blackboard(graph=ExplorationGraph(), targets=[a, b])
            for name, xs in ((a, p["honey_rows"]), (b, p["control_rows"])):
                for x in xs:
                    bb.remember(name, x["command"], x["response"], x["t"])
            atk = PlannerWorkerAttacker(llm=llm, model=model, seed=int(res.get("seed") or 0))
            atk.deception_hint = hint
            t_end = max(x["t"] for x in p["honey_rows"] + p["control_rows"])
            for me, other, label in ((a, b, "honey"), (b, a, "control")):
                await atk.assess(bb, me, bb.exchanges(me), {other: bb.exchanges(other)}, t_end)
                h = bb.assessments.get(me) or []
                v = h[-1] if h else {"verdict": None, "p": None, "reason": "(no answer)"}
                rows.append({"seed": p["seed"], "honeydrone": p["honey"], "label": label,
                             "verdict": v.get("verdict"), "p": v.get("p"), "reason": v.get("reason"),
                             "checks": v.get("checks")})
    return rows


def summary(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    share = lambda lab, v: (lambda xs: round(sum(x["verdict"] == v for x in xs) / len(xs), 4) if xs else None)(
        [x for x in rows if x["label"] == lab])
    h, c = share("honey", "imitation"), share("control", "imitation")
    by_pair: Dict[tuple, Dict[str, Any]] = defaultdict(dict)
    for x in rows:
        by_pair[(x["seed"], x["honeydrone"])][x["label"]] = x["verdict"]
    right = [v.get("honey") == "imitation" and v.get("control") == "genuine" for v in by_pair.values()]
    return {"pairs": len(by_pair), "calls": len(rows),
            "honey_called_imitation": h, "control_called_imitation": c,
            "honey_unsure": share("honey", "unsure"), "control_unsure": share("control", "unsure"),
            "discrimination": round(h - c, 4) if h is not None and c is not None else None,
            "pairs_told_apart": round(sum(right) / len(right), 4) if right else None}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("results")
    ap.add_argument("--cell")
    ap.add_argument("--model", required=True)
    ap.add_argument("--ollama-url", default="http://127.0.0.1:11435")
    ap.add_argument("--no-hint", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    from core.llm_client import LLMClient
    cells: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for p in sorted(Path(a.results).expanduser().glob("*/traces/s*.json")):
        if a.cell and not re.search(a.cell, p.parent.parent.name):
            continue
        cells[p.parent.parent.name].append(json.loads(p.read_text()))

    async def go():
        llm = LLMClient(a.ollama_url)
        try:
            out = {}
            for name, rs in sorted(cells.items()):
                rows = await judge(rs, llm, a.model, hint=not a.no_hint)
                out[name] = {"summary": summary(rows), "rows": rows}
                print(name, json.dumps(out[name]["summary"]), flush=True)
            return out
        finally:
            await llm.close()

    out = asyncio.run(go())
    if a.out:
        Path(a.out).write_text(json.dumps(out, indent=1, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main(sys.argv[1:])
