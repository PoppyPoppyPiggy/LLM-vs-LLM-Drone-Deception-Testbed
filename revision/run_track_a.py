#!/usr/bin/env python3
"""revision/run_track_a.py — launch the Track A experiment cells (plan items E1-E12).

Run this on the machine that serves the models (Ollama with qwen2.5 0.5b/1.5b/7b/14b,
nomic-embed-text, and the other-family models named below). It calls run.py once per
cell; every cell uses the same seeds, timeout and temperatures so cells differ only in
the factor under test (reviewer 2 points 6, 7 and 13).

  python3 revision/run_track_a.py --list                 # show experiments and cells
  python3 revision/run_track_a.py E5 E6 --dry-run        # print the commands only
  python3 revision/run_track_a.py E5 E6                  # run them
  python3 revision/run_track_a.py all --seeds 0-15

A cell whose results.csv already exists is skipped, so an interrupted batch can be
restarted. Outputs go to --out (default results_revision/<cell>/), each with
config_used.yaml, traces/, retrieval.jsonl and llm_io.jsonl (all prompts and responses).
Then: python3 revision/analyze.py results_revision --out revision_out ...
"""
from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# common settings for every revision cell (one timeout, one temperature for all roles)
COMMON = ["--timeout-sec", "120", "--temp-attacker", "0.7", "--temp-deceiver", "0.7",
          "--temp-reviewer", "0.7", "--temp-observer", "0.7", "--io-log"]

RAG = ["fid_filler", "fid_poison", "fid_weak", "fid_strong"]


def experiments(other_attacker: str, other_estimator: str):
    E = {}
    # E1: open loop — the attacker's belief is not fed by the estimator; outcomes are scored afterwards
    E["E1"] = {f"e1_{loop}_{r}": ["--eval-loop", loop, "--deceiver-rag", r, "--blind-retrieval", "on"]
               for loop in ("closed", "open") for r in ("fid_filler", "fid_strong")}
    # E5: non-LLM defender baselines vs the LLM defender (no retrieval)
    E["E5"] = {"e5_llm": ["--deceiver-rag", "none"],
               "e5_random": ["--deceiver-policy", "random"],
               "e5_stage_rule": ["--deceiver-policy", "stage_rule"],
               **{f"e5_fixed{k}": ["--deceiver-policy", f"fixed:{k}"] for k in range(5)}}
    # E6: compute-matched defender structures (second call in both two-call arms)
    E["E6"] = {f"e6_{s}": ["--deceiver-structure", s, "--sync-executed", "on"]
               for s in ("single", "self_review", "multi")}
    # E7: sensitivity of the outcome rule (tau is varied post hoc in analyze.py)
    E["E7"] = {"e7_alpha0.4": ["--obs-confidence", "0.4"],
               "e7_alpha0.8": ["--obs-confidence", "0.8"],
               "e7_cue_once": ["--cue-once-per-visit", "on"],
               "e7_cue_x0.5": ["--cue-weight-scale", "0.5"],
               "e7_cue_x1.5": ["--cue-weight-scale", "1.5"],
               "e7_fixed_conf0.5": ["--fixed-estimator-confidence", "0.5"]}
    # E8: retrieval ladder again with the condition name and corpus headers hidden
    E["E8"] = {f"e8_blind_{r}": ["--deceiver-rag", r, "--blind-retrieval", "on"] for r in RAG}
    # E9: what the defender is told about the estimator score
    E["E9"] = {f"e9_{lab}": ["--feedback-label", lab] for lab in ("p_real", "neutral", "none")}
    # E10: attacker judges from the responses themselves, not from a scalar
    E["E10"] = {f"e10_direct_{r}": ["--attacker-view", "direct", "--deceiver-rag", r, "--blind-retrieval", "on"]
                for r in ("fid_filler", "fid_strong")}
    E["E10"].update({"e10_direct_multi": ["--attacker-view", "direct", "--attacker-structure", "multi"]})
    # E11: other-family attacker and estimator
    E["E11"] = {"e11_attacker_other": ["--model-attacker", other_attacker],
                "e11_estimator_other": ["--model-observer", other_estimator]}
    # E12: model-size ladder rerun under the common timeout and temperatures
    E["E12"] = {f"e12_cap_{s}": ["--model-attacker", f"qwen2.5:{s}"] for s in ("0.5b", "1.5b", "7b", "14b")}
    return E


def parse_seeds(s: str) -> str:
    out = []
    for part in s.split(","):
        if "-" in part:
            a, b = part.split("-"); out += list(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return ",".join(map(str, out))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("which", nargs="*", default=[], help="E1 E5 ... or all")
    ap.add_argument("--seeds", default="0-15")
    ap.add_argument("--episodes", type=int, default=1)
    ap.add_argument("--max-turns", type=int, default=12)
    ap.add_argument("--out", default=str(ROOT / "results_revision"))
    ap.add_argument("--other-attacker", default="llama3.1:8b")
    ap.add_argument("--other-estimator", default="llama3.1:8b")
    ap.add_argument("--only", default=None, help="substring of cell name")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    E = experiments(a.other_attacker, a.other_estimator)
    if a.list or not a.which:
        for k, cells in E.items():
            print(f"{k}: {len(cells)} cells -> " + ", ".join(cells))
        return 0
    keys = list(E) if "all" in a.which else a.which
    seeds = parse_seeds(a.seeds)
    n_ep = len(seeds.split(",")) * a.episodes
    todo = []
    for k in keys:
        for tag, extra in E[k].items():
            if a.only and a.only not in tag:
                continue
            todo.append((k, tag, extra))
    print(f"{len(todo)} cells x {n_ep} episodes = {len(todo) * n_ep} episodes")
    for k, tag, extra in todo:
        if (Path(a.out) / tag / "results.csv").exists():
            print(f"skip {tag} (done)"); continue
        cmd = [sys.executable, str(ROOT / "run.py"), "--seeds", seeds, "--episodes", str(a.episodes),
               "--max-turns", str(a.max_turns), "--tag", tag, "--out", a.out, *COMMON, *extra]
        print(f"[{k}] " + " ".join(shlex.quote(c) for c in cmd), flush=True)
        if a.dry_run:
            continue
        t0 = time.time()
        rc = subprocess.call(cmd, cwd=ROOT)
        print(f"[{k}] {tag} rc={rc} {time.time() - t0:.0f}s", flush=True)
        if rc != 0:
            return rc
    return 0


if __name__ == "__main__":
    sys.exit(main())
