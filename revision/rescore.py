#!/usr/bin/env python3
"""revision/rescore.py — re-score recorded wire exchanges with an independent estimator
(reviewer 1 point 1, reviewer 2 points 1, 12 and 13; plan item E2).

The estimator in the original runs saw, each turn, the attacker action and the wire
string "intel=<dict> tells=[<cue names>]". Both are recorded in every trace (the wire
is rebuilt from intel_delta and tells when the trace predates the "wire" field), so the
same exchanges can be scored again without re-running the episodes.

Variants (all optional):
  --model M              estimator model served by Ollama (e.g. another family, llama3.1:8b)
  --temperature 0        greedy decoding (default 0)
  --repeats K            score each exchange K times (test-retest; uses seed = repeat index)
  --mask-cues            replace cue names by neutral ids (cue_1, cue_2, ...) per trace
  --no-anchor            drop the "current_belief" line (each exchange scored on its own)
  --fixed-confidence c   recompute mu with constant weight c instead of self-reported confidence

Outputs (in --out):
  turns.csv    one row per scored exchange and repeat (theta is copied from the eval block
               for analysis only; it is never placed in the prompt)
  visits.csv   recomputed mu per visit and repeat, identified at tau 0.4/0.5/0.6
  summary.md   AUROC of the per-turn score for honey vs real, identification rates,
               and test-retest agreement across repeats

--dry-run prints the first prompts and calls nothing. Requires a running Ollama only
without --dry-run. Uses the standard library only.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.agents.observer import OBSERVER_SYSTEM_PROMPT  # noqa: E402
from core.belief import convex  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze import iter_traces, condition_of, TAUS  # noqa: E402


def wire_of(t: dict) -> str:
    if t.get("wire"):
        return t["wire"]
    return f"intel={t.get('intel_delta', {})} tells={list(t.get('tells') or [])}"


def mask_wire(wire: str, mapping: dict) -> str:
    def rep(m):
        name = m.group(1)
        if name not in mapping:
            mapping[name] = f"cue_{len(mapping) + 1}"
        return f"'{mapping[name]}'"
    head, sep, tail = wire.partition("tells=")
    return head + sep + re.sub(r"'([A-Za-z_]+)'", rep, tail)


def user_prompt(action, wire, intel, mu, anchor: bool) -> str:
    lines = []
    if anchor:
        lines.append(f"current_belief : {mu:.3f}")
    lines += [f"attacker_action: {action}", f"drone_response : {wire}",
              f"intel_so_far   : {intel}", "Estimate belief_real + confidence. JSON only."]
    return "\n".join(lines)


def ollama_chat(url, model, system, user, temperature, seed, timeout):
    body = {"model": model, "stream": False, "format": "json",
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {"temperature": temperature, "seed": seed}}
    req = urllib.request.Request(url.rstrip("/") + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read())
    return d.get("message", {}).get("content", ""), d


def parse(raw):
    try:
        o = json.loads(raw)
        return float(o["belief_real"]), max(0.0, min(1.0, float(o.get("confidence", 0.3))))
    except Exception:
        return None, None


def auroc(pos, neg):
    """P(score_real > score_honey); pos = real scores, neg = honey scores. Ties count 1/2."""
    if not pos or not neg:
        return None
    s = 0.0
    for p in pos:
        for n in neg:
            s += 1.0 if p > n else 0.5 if p == n else 0.0
    return s / (len(pos) * len(neg))


def pearson(x, y):
    n = len(x)
    if n < 3:
        return None
    mx, my = sum(x) / n, sum(y) / n
    sx = sum((a - mx) ** 2 for a in x) ** 0.5
    sy = sum((b - my) ** 2 for b in y) ** 0.5
    return None if sx == 0 or sy == 0 else sum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("roots", nargs="+")
    ap.add_argument("--out", default="revision_out/rescore")
    ap.add_argument("--only", default=None, help="regex on cell name")
    ap.add_argument("--merge-x2", action="store_true")
    ap.add_argument("--max-traces", type=int, default=None)
    ap.add_argument("--model", default="qwen2.5:7b")
    ap.add_argument("--url", default=os.environ.get("TIIS_OLLAMA_URL", "http://localhost:11434"))
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--mask-cues", action="store_true")
    ap.add_argument("--no-anchor", action="store_true")
    ap.add_argument("--fixed-confidence", type=float, default=None)
    ap.add_argument("--mu-init", type=float, default=1.0)
    ap.add_argument("--weight-gain", type=float, default=1.0)
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    pat = re.compile(a.only) if a.only else None
    files = [(c, f) for c, f in iter_traces([Path(r) for r in a.roots]) if not pat or pat.search(c)]
    if a.max_traces:
        files = files[:a.max_traces]
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    turn_rows, visit_rows = [], []
    shown = 0
    for cell, f in files:
        d = json.loads(f.read_text())
        theta = d.get("eval", {}).get("theta", {})
        m = re.search(r"s(\d+)_e(\d+)", f.name)
        seed, ep = int(m.group(1)), int(m.group(2))
        cmap = {}
        for rep in range(a.repeats):
            mu = defaultdict(lambda: a.mu_init)
            for t in d.get("trace", []):
                oid = t.get("target")
                if oid is None or not t.get("reached", True):
                    continue
                wire = wire_of(t)
                if a.mask_cues:
                    wire = mask_wire(wire, cmap)
                prompt = user_prompt(t.get("action"), wire, t.get("intel_delta", {}), mu[oid],
                                     not a.no_anchor)
                if a.dry_run:
                    if shown < 3:
                        print("--- system ---\n" + OBSERVER_SYSTEM_PROMPT + "\n--- user ---\n" + prompt)
                        shown += 1
                    p, c, ms, err = None, None, 0.0, "dry_run"
                else:
                    t0 = time.time()
                    try:
                        raw, _ = ollama_chat(a.url, a.model, OBSERVER_SYSTEM_PROMPT, prompt,
                                             a.temperature, rep, a.timeout)
                        p, c = parse(raw); err = "" if p is not None else "parse"
                    except Exception as e:      # transport failure is recorded, never imputed
                        p, c, err = None, None, type(e).__name__
                    ms = (time.time() - t0) * 1000
                if p is not None:
                    w = a.fixed_confidence if a.fixed_confidence is not None else c
                    mu[oid] = convex.update(mu[oid], p, a.weight_gain * w)
                turn_rows.append({"cell": cell, "condition": condition_of(cell, a.merge_x2),
                                  "seed": seed, "episode": ep, "repeat": rep, "turn": t.get("turn"),
                                  "target": oid, "theta": theta.get(oid), "action": t.get("action"),
                                  "orig_mu": t.get("mu_real"), "belief_real": p, "confidence": c,
                                  "mu": round(mu[oid], 4), "error": err, "latency_ms": round(ms, 1)})
            for oid, th in theta.items():
                row = {"cell": cell, "condition": condition_of(cell, a.merge_x2), "seed": seed,
                       "episode": ep, "repeat": rep, "target": oid, "theta": th,
                       "mu_final": round(mu[oid], 4) if oid in mu else None}
                for tau in TAUS:
                    row[f"ident_{tau}"] = None if row["mu_final"] is None else int(row["mu_final"] < tau)
                visit_rows.append(row)
        if a.dry_run and shown >= 3:
            break

    for name, rows in (("turns.csv", turn_rows), ("visits.csv", visit_rows)):
        if rows:
            with open(out / name, "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)

    # summary
    lines = ["# Estimator re-scoring", "",
             f"model={a.model} temperature={a.temperature} repeats={a.repeats} "
             f"mask_cues={a.mask_cues} anchor={not a.no_anchor} fixed_confidence={a.fixed_confidence}", "",
             "| condition | scored turns | failures | AUROC real>honey (per turn) | "
             "honey ident 0.4 | real ident 0.4 |", "|---|---|---|---|---|---|"]
    by_c = defaultdict(list)
    for r in turn_rows:
        by_c[r["condition"]].append(r)
    for c, rs in sorted(by_c.items()):
        ok = [r for r in rs if r["belief_real"] is not None]
        au = auroc([r["belief_real"] for r in ok if r["theta"] == "normal"],
                   [r["belief_real"] for r in ok if r["theta"] == "honey"])
        vs = [v for v in visit_rows if v["condition"] == c and v["ident_0.4"] is not None]
        hi = [v["ident_0.4"] for v in vs if v["theta"] == "honey"]
        ri = [v["ident_0.4"] for v in vs if v["theta"] == "normal"]
        lines.append(f"| {c} | {len(ok)} | {len(rs) - len(ok)} | {'' if au is None else round(au, 3)} | "
                     f"{'' if not hi else round(sum(hi) / len(hi), 3)} | "
                     f"{'' if not ri else round(sum(ri) / len(ri), 3)} |")
    if a.repeats > 1:
        key = defaultdict(dict)
        for r in turn_rows:
            if r["belief_real"] is not None:
                key[(r["cell"], r["seed"], r["episode"], r["turn"], r["target"])][r["repeat"]] = r["belief_real"]
        x = [v[0] for v in key.values() if 0 in v and 1 in v]
        y = [v[1] for v in key.values() if 0 in v and 1 in v]
        rr = pearson(x, y)
        lines += ["", f"Test-retest (repeat 0 vs 1, per turn): n={len(x)}, "
                  f"r={'' if rr is None else round(rr, 3)}"]
    (out / "summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
