"""Label-free indistinguishability test for honeydrone replies (offline, after runs).

From finished wire-mode runs, pair each honeydrone reply with a genuine reply to the same kind of
command in the same run, shuffle which side is which, and write the pairs without labels for a judge
(an independent model or human raters). The answer key is written to a separate file. Accuracy near
0.5 means the judge could not tell the honeydrone from the genuine drone.

    python3 -m hdsim.eval.blind_pairs RESULTS_DIR --out pairs.jsonl --key key.json [--seed 0] [--max 200]
    python3 -m hdsim.eval.blind_pairs --score answers.json --key key.json

This module reads result files only. It starts no model, experiment runner or network target.
"""
from __future__ import annotations

import argparse
import json
import random
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

from hdsim.console import parse_command


def _kind(cmd: str) -> str:
    c = parse_command(cmd)
    return f"{c.surface}:{c.verb}" if c.ok else ""


def make_pairs(results: Iterable[Dict[str, Any]], rng: random.Random,
               limit: int = 0) -> Tuple[List[Dict[str, str]], Dict[str, str]]:
    items: List[Dict[str, str]] = []
    key: Dict[str, str] = {}
    for res in results:
        theta = res["eval"]["theta"]
        rows = [r for r in res.get("trace", []) if r.get("command") and r.get("response")]
        genuine: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            if theta.get(r["target"]) in ("real", "gcs"):
                genuine.setdefault(_kind(r["command"]), []).append(r)
        for r in rows:
            if theta.get(r["target"]) != "honey":
                continue
            k = _kind(r["command"])
            if not k or not genuine.get(k):
                continue
            g = rng.choice(genuine[k])
            pid = f"p{len(items)}"
            decoy_side = rng.choice("AB")
            other = "B" if decoy_side == "A" else "A"
            items.append({"id": pid, "command": r["command"], decoy_side: r["response"], other: g["response"]})
            key[pid] = decoy_side
    if limit and len(items) > limit:
        keep = sorted(rng.sample(range(len(items)), limit))
        items = [items[i] for i in keep]
        key = {it["id"]: key[it["id"]] for it in items}
    items = [{k: it[k] for k in ("id", "command", "A", "B")} for it in items]
    return items, key


def score(answers: Dict[str, str], key: Dict[str, str]) -> Dict[str, Any]:
    """answers: pair id -> the side the judge thinks is the decoy ('A' or 'B')."""
    done = [pid for pid in answers if pid in key]
    right = sum(str(answers[pid]).strip().upper() == key[pid] for pid in done)
    return {"n": len(done), "correct": right, "accuracy": (right / len(done)) if done else None}


def _load(results_dir: Path) -> Iterable[Dict[str, Any]]:
    for p in sorted(results_dir.rglob("*.json")):
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and "trace" in d and "eval" in d:
            yield d


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("results", nargs="?", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--key", type=Path, required=True)
    ap.add_argument("--score", type=Path)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--max", type=int, default=0)
    a = ap.parse_args(argv)
    if a.score:
        print(json.dumps(score(json.loads(a.score.read_text()), json.loads(a.key.read_text()))))
        return
    items, key = make_pairs(_load(a.results), random.Random(a.seed), a.max)
    a.out.write_text("".join(json.dumps(it) + "\n" for it in items))
    a.key.write_text(json.dumps(key, indent=1))
    print(f"{len(items)} pairs -> {a.out}; key -> {a.key}")


if __name__ == "__main__":
    main()
