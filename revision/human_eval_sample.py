#!/usr/bin/env python3
"""revision/human_eval_sample.py — draw a blinded, stratified sample of visits for the
human credibility check (reviewer 1 point 1, reviewer 2 point 1; plan item E3).

Each sampled visit becomes one item: the sequence of attacker actions and the responses
the attacker saw on that target (the wire), nothing else. Ground truth, condition,
model size, estimator scores and outcomes go to a separate key file that raters do not
receive.

Outputs (in --out):
  items.csv          item_id, transcript                  -> give to raters
  rating_form.csv    item_id, rater, judgment(real|honeypot), confidence(1-5), note
  key.csv            item_id -> cell, condition, seed, episode, target, theta,
                     estimator mu_final, identified, rounds   (keep away from raters)

Usage
  python3 revision/human_eval_sample.py results/ --n 100 --per-theta 50 --seed 20261214 \
      --only "^(cap|struct)_" --out revision_out/human_eval
Then, after rating:  python3 revision/human_eval_sample.py --score revision_out/human_eval
(computes per-rater accuracy against theta, Cohen's kappa between two raters, and the
correlation between human honeypot judgments and the estimator's mu_final).
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze import iter_traces, condition_of  # noqa: E402
from rescore import wire_of, pearson  # noqa: E402


def collect(roots, only, merge_x2, min_turns):
    pat = re.compile(only) if only else None
    items = []
    for cell, f in iter_traces([Path(r) for r in roots]):
        if pat and not pat.search(cell):
            continue
        d = json.loads(f.read_text())
        m = re.search(r"s(\d+)_e(\d+)", f.name)
        ev = d.get("eval", {})
        for oid, th in ev.get("theta", {}).items():
            if th not in ("honey", "normal"):
                continue
            turns = [t for t in d.get("trace", []) if t.get("target") == oid and t.get("reached", True)]
            if len(turns) < min_turns:
                continue
            pt = ev.get("per_target", {}).get(oid, {})
            lines = [f"{i + 1}. attacker: {t.get('action')}  |  response: {wire_of(t)}"
                     for i, t in enumerate(turns)]
            items.append({"cell": cell, "condition": condition_of(cell, merge_x2),
                          "seed": int(m.group(1)), "episode": int(m.group(2)), "target": oid,
                          "theta": th, "mu_final": pt.get("mu_final"),
                          "identified": int(pt.get("resolved") == "identified"),
                          "rounds": pt.get("rounds"), "transcript": "\n".join(lines)})
    return items


def sample(items, n, per_theta, seed):
    rng = random.Random(seed)
    by = defaultdict(list)
    for it in items:
        by[it["theta"]].append(it)
    out = []
    for th in ("honey", "normal"):
        pool = by[th]
        # stratify by condition inside each theta so no condition dominates
        by_c = defaultdict(list)
        for it in pool:
            by_c[it["condition"]].append(it)
        for v in by_c.values():
            rng.shuffle(v)
        k = min(per_theta, len(pool))
        picked, conds = [], sorted(by_c)
        while len(picked) < k:
            for c in conds:
                if by_c[c] and len(picked) < k:
                    picked.append(by_c[c].pop())
        out += picked
    rng.shuffle(out)
    return out[:n]


def write(out, chosen, raters):
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "items.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["item_id", "transcript"])
        for i, it in enumerate(chosen, 1):
            w.writerow([f"V{i:03d}", it["transcript"]])
    with open(out / "rating_form.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["item_id", "rater", "judgment", "confidence", "note"])
        for r in raters:
            for i in range(1, len(chosen) + 1):
                w.writerow([f"V{i:03d}", r, "", "", ""])
    keys = ["cell", "condition", "seed", "episode", "target", "theta", "mu_final", "identified", "rounds"]
    with open(out / "key.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["item_id"] + keys)
        for i, it in enumerate(chosen, 1):
            w.writerow([f"V{i:03d}"] + [it[k] for k in keys])


def kappa(a, b):
    n = len(a)
    if not n:
        return None
    po = sum(x == y for x, y in zip(a, b)) / n
    cats = set(a) | set(b)
    pe = sum((a.count(c) / n) * (b.count(c) / n) for c in cats)
    return None if pe == 1 else (po - pe) / (1 - pe)


def score(folder: Path):
    key = {r["item_id"]: r for r in csv.DictReader(open(folder / "key.csv"))}
    ratings = defaultdict(dict)
    for r in csv.DictReader(open(folder / "rating_form.csv")):
        j = (r["judgment"] or "").strip().lower()
        if j in ("real", "honeypot"):
            ratings[r["rater"]][r["item_id"]] = j
    lines = ["# Human evaluation", ""]
    for rater, rs in sorted(ratings.items()):
        acc = [(rs[i] == "honeypot") == (key[i]["theta"] == "honey") for i in rs]
        lines.append(f"- {rater}: n={len(rs)}, accuracy={sum(acc) / len(acc):.3f}")
    names = sorted(ratings)
    if len(names) >= 2:
        common = sorted(set(ratings[names[0]]) & set(ratings[names[1]]))
        k = kappa([ratings[names[0]][i] for i in common], [ratings[names[1]][i] for i in common])
        lines.append(f"- Cohen's kappa {names[0]} vs {names[1]}: n={len(common)}, "
                     f"kappa={'' if k is None else round(k, 3)}")
    # human honeypot share vs estimator mu_final (items with a score)
    hx, hy = [], []
    for i, kr in key.items():
        votes = [ratings[r][i] == "honeypot" for r in names if i in ratings[r]]
        if votes and kr["mu_final"] not in ("", "None"):
            hx.append(sum(votes) / len(votes)); hy.append(float(kr["mu_final"]))
    rr = pearson(hx, hy)
    lines.append(f"- correlation(human honeypot share, estimator mu_final): n={len(hx)}, "
                 f"r={'' if rr is None else round(rr, 3)} (agreement means negative r)")
    (folder / "human_eval_summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("roots", nargs="*")
    ap.add_argument("--out", default="revision_out/human_eval")
    ap.add_argument("--only", default=None)
    ap.add_argument("--merge-x2", action="store_true")
    ap.add_argument("--n", type=int, default=100)
    ap.add_argument("--per-theta", type=int, default=50)
    ap.add_argument("--min-turns", type=int, default=2)
    ap.add_argument("--seed", type=int, default=20261214)
    ap.add_argument("--raters", default="R1,R2")
    ap.add_argument("--score", default=None, help="folder with rated rating_form.csv + key.csv")
    a = ap.parse_args(argv)
    if a.score:
        score(Path(a.score)); return 0
    items = collect(a.roots, a.only, a.merge_x2, a.min_turns)
    chosen = sample(items, a.n, a.per_theta, a.seed)
    write(Path(a.out), chosen, [r.strip() for r in a.raters.split(",") if r.strip()])
    print(f"{len(items)} eligible visits, {len(chosen)} sampled -> {a.out}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
