#!/usr/bin/env python3
"""revision/analyze.py — offline re-analysis of episode traces for the TIIS revision.

Reads results/<cell>/traces/s<seed>_e<ep>.json (original manuscript traces and Track A
traces share this format; fields added in the revision are optional) and writes:

  visits.csv     one row per (cell, seed, episode, target) visit
  episodes.csv   one row per episode: tokens / calls / fallbacks by role, turns, termination
  summary.csv    one row per condition: visit counts, exclusions, identification rate at
                 tau in {0.4, 0.5, 0.6}, assessed-only rate, retained turns, RMST, tokens
  tactics.csv    deceiver skill distribution per condition x phase (+ stage-rule share)
  contrasts.csv  paired seed-cluster contrasts with bootstrap CI, sign-flip p and Holm
  report.md      the same tables as Markdown

No LLM, network or Ollama access. Ground-truth labels (theta) are read from the eval
section only, which the agents never see.

Usage
  python3 revision/analyze.py results/ --out revision_out \
      --merge-x2 --contrast "rag_strong_vs_filler=rqf_fid_filler,rqf_fid_strong" \
      --confirmatory rag_strong_vs_filler
A condition is the cell directory name; with --merge-x2 a trailing "_x2" is dropped so
the replication seeds join their base cell. Contrast "name=A,B" estimates B - A.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.deception.skills import DEFENDER_SKILLS_5, STAGE_OPTIMAL_5  # noqa: E402

TAUS = (0.4, 0.5, 0.6)
TRACE_RE = re.compile(r"s(\d+)_e(\d+)\.json$")


# ───────────────────────── loading ─────────────────────────
def iter_traces(roots: Iterable[Path]) -> Iterable[Tuple[str, Path]]:
    for root in roots:
        root = Path(root)
        if (root / "traces").is_dir():                       # a single cell directory
            cells = [root]
        else:
            cells = sorted(p for p in root.iterdir() if (p / "traces").is_dir())
        for cell in cells:
            for f in sorted((cell / "traces").glob("s*_e*.json")):
                yield cell.name, f


def condition_of(cell: str, merge_x2: bool) -> str:
    return re.sub(r"_x\d+$", "", cell) if merge_x2 else cell


def _num(v) -> Optional[float]:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


# ───────────────────────── per-trace extraction ─────────────────────────
def extract(cell: str, cond: str, path: Path, mu_init: float = 1.0
            ) -> Tuple[Dict, List[Dict], List[Dict]]:
    d = json.loads(path.read_text())
    m = TRACE_RE.search(path.name)
    seed, ep = int(m.group(1)), int(m.group(2))
    trace = d.get("trace", [])
    ev = d.get("eval", {})
    theta = ev.get("theta", {})
    pt = ev.get("per_target", {})
    rev = d.get("revision") or {}
    max_turns = d.get("summary", {}).get("turns")

    by_t = defaultdict(list)
    for t in trace:
        if t.get("target") is not None:
            by_t[t["target"]].append(t)

    visits = []
    for oid, th in theta.items():
        p = pt.get(oid, {})
        turns = by_t.get(oid, [])
        reached = [t for t in turns if t.get("reached", True)]
        mu_final = _num(p.get("mu_final"))
        # assessed: explicit count (revision traces) or proxy = estimator output moved mu
        n_assessed = p.get("n_assessed")
        if n_assessed is None:
            obs = [t for t in reached if t.get("obs_p") is not None]
            if obs:
                n_assessed = len(obs)
            else:   # original traces: mu stays exactly at the prior when never assessed
                n_assessed = sum(1 for t in reached if _num(t.get("mu_real")) not in (None, mu_init))
                n_assessed = n_assessed if n_assessed or mu_final in (None, mu_init) else 1
        first_ident = next((t["turn"] for t in turns if t.get("outcome") == "identified"), None)
        judg = [t.get("judgment") for t in turns if t.get("judgment")]
        ph = [_num(t.get("p_honey")) for t in turns if _num(t.get("p_honey")) is not None]
        row = {
            "cell": cell, "condition": cond, "seed": seed, "episode": ep, "target": oid,
            "theta": th, "rounds": int(p.get("rounds", len(turns)) or 0),
            "engaged": int((p.get("rounds", len(turns)) or 0) > 0),
            "resolved": p.get("resolved"), "mu_final": mu_final,
            "n_assessed": int(n_assessed), "assessed": int(n_assessed > 0),
            "first_ident_turn": first_ident,
            "n_tells": sum(len(t.get("tells") or []) for t in turns),
            "n_judgments": len(judg),
            "frac_judged_honey": round(sum(j == "honey" for j in judg) / len(judg), 4) if judg else None,
            "final_p_honey": ph[-1] if ph else None,
            "mean_p_honey": round(sum(ph) / len(ph), 4) if ph else None,
            "breached": int(p.get("resolved") == "breached"),
            "max_turns": max_turns,
        }
        for tau in TAUS:
            row[f"ident_{tau}"] = int(p.get("resolved") == "identified"
                                      or (mu_final is not None and mu_final < tau))
        visits.append(row)

    # tactic rows (honey deceiver turns only)
    tactics = []
    for t in trace:
        k = t.get("deceiver_skill")
        if k is None:
            continue
        tactics.append({"condition": cond, "seed": seed, "episode": ep, "target": t.get("target"),
                        "phase": int(t.get("phase", 0) or 0), "skill": int(k),
                        "proposed": t.get("def_proposed"), "revised": t.get("def_revised")})

    # tokens / calls by role
    roles = defaultdict(lambda: {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
                                 "fallbacks": 0, "latency_ms": 0.0})
    for c in d.get("calls", []):
        r = c.get("role") or "unknown"
        if c.get("subrole"):
            r = f"{r}.{c['subrole']}"
        roles[r]["calls"] += 1
        roles[r]["prompt_tokens"] += int(c.get("prompt_tokens") or 0)
        roles[r]["completion_tokens"] += int(c.get("completion_tokens") or 0)
        roles[r]["fallbacks"] += int(bool(c.get("fallback")))
        roles[r]["latency_ms"] += float(c.get("latency_ms") or 0.0)
    honey = [v for v in visits if v["theta"] == "honey"]
    real = [v for v in visits if v["theta"] == "normal"]
    ep_row = {
        "cell": cell, "condition": cond, "seed": seed, "episode": ep,
        "turns": max_turns, "config_sha16": d.get("config_sha16"),
        "honey_identified_any": int(any(v["ident_0.4"] for v in honey if v["engaged"])),
        "real_breached_any": int(any(v["breached"] for v in real)),
        "honey_rounds": sum(v["rounds"] for v in honey),
        "real_rounds": sum(v["rounds"] for v in real),
        "fallback_atk": d.get("summary", {}).get("fallback_atk"),
        "fallback_def": d.get("summary", {}).get("fallback_def"),
        "total_tokens": sum(r["prompt_tokens"] + r["completion_tokens"] for r in roles.values()),
        "revision": json.dumps(rev, sort_keys=True) if rev else "",
    }
    for r, v in sorted(roles.items()):
        ep_row[f"tok_{r}"] = v["prompt_tokens"] + v["completion_tokens"]
        ep_row[f"calls_{r}"] = v["calls"]
        ep_row[f"fb_{r}"] = v["fallbacks"]
    return ep_row, visits, tactics


# ───────────────────────── statistics ─────────────────────────
def mean(xs) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def auroc(pos, neg) -> Optional[float]:
    """P(score_pos > score_neg), ties 1/2. 0.5 = the attacker cannot tell honey from real."""
    if not pos or not neg:
        return None
    tot = sum(1.0 if p > n else 0.5 if p == n else 0.0 for p in pos for n in neg)
    return tot / (len(pos) * len(neg))


def km_rmst(times: List[int], events: List[int], horizon: int) -> Optional[float]:
    """Restricted mean survival time of 'not yet identified' up to horizon (Kaplan-Meier)."""
    if not times:
        return None
    pts = sorted(zip(times, events))
    s, area, last_t, n = 1.0, 0.0, 0, len(pts)
    i = 0
    while i < len(pts):
        t = min(pts[i][0], horizon)
        area += s * (t - last_t)
        last_t = t
        if pts[i][0] > horizon:
            break
        d = c = 0
        tt = pts[i][0]
        while i < len(pts) and pts[i][0] == tt:
            d += pts[i][1]; c += 1; i += 1
        if n > 0:
            s *= 1 - d / n
        n -= c
    area += s * max(0, horizon - last_t)
    return area


def seed_means(visits: List[Dict], metric: str, filt) -> Dict[int, float]:
    by = defaultdict(list)
    for v in visits:
        if filt(v) and v.get(metric) is not None:
            by[v["seed"]].append(float(v[metric]))
    return {s: sum(x) / len(x) for s, x in by.items()}


def paired_contrast(va: Dict[int, List[float]], vb: Dict[int, List[float]],
                    n_boot: int = 5000, rng: Optional[random.Random] = None) -> Dict:
    """B - A on visit means, clustered and paired by seed.
    va/vb: seed -> list of visit values. Seeds present in both are used."""
    rng = rng or random.Random(20261214)
    seeds = sorted(set(va) & set(vb))
    if len(seeds) < 2:
        return {"n_seeds": len(seeds), "diff": None, "lo": None, "hi": None, "p": None}

    def diff(sample):
        a = [x for s in sample for x in va[s]]
        b = [x for s in sample for x in vb[s]]
        return sum(b) / len(b) - sum(a) / len(a)

    obs = diff(seeds)
    boots = sorted(diff([rng.choice(seeds) for _ in seeds]) for _ in range(n_boot))
    lo, hi = boots[int(0.025 * n_boot)], boots[int(0.975 * n_boot) - 1]
    # sign-flip permutation on seed-level differences (exact when 2^k is small)
    dk = [mean(vb[s]) - mean(va[s]) for s in seeds]
    t0 = abs(sum(dk))
    k = len(dk)
    if k <= 16:
        cnt = tot = 0
        for mask in range(1 << k):
            tot += 1
            cnt += abs(sum(x if (mask >> j) & 1 else -x for j, x in enumerate(dk))) >= t0 - 1e-12
    else:
        tot, cnt = 20000, 0
        for _ in range(tot):
            cnt += abs(sum(x if rng.random() < 0.5 else -x for x in dk)) >= t0 - 1e-12
    return {"n_seeds": k, "diff": obs, "lo": lo, "hi": hi, "p": cnt / tot}


def holm(ps: Dict[str, float]) -> Dict[str, float]:
    items = sorted((p, k) for k, p in ps.items() if p is not None)
    m, out, run = len(items), {}, 0.0
    for i, (p, k) in enumerate(items):
        run = max(run, min(1.0, (m - i) * p))
        out[k] = run
    return out


# ───────────────────────── summaries ─────────────────────────
def summarize(visits, episodes, tactics, horizon):
    by_c = defaultdict(list)
    for v in visits:
        by_c[v["condition"]].append(v)
    by_e = defaultdict(list)
    for e in episodes:
        by_e[e["condition"]].append(e)
    rows = []
    for c in sorted(by_c):
        vs = by_c[c]
        hv = [v for v in vs if v["theta"] == "honey"]
        eng = [v for v in hv if v["engaged"]]
        ass = [v for v in eng if v["assessed"]]
        rv = [v for v in vs if v["theta"] == "normal"]
        eps = by_e[c]
        r = {"condition": c,
             "n_episodes": len(eps), "n_seeds": len({e["seed"] for e in eps}),
             "honey_visits": len(hv), "honey_engaged": len(eng),
             "excluded_not_engaged": len(hv) - len(eng),
             "engaged_unassessed": len(eng) - len(ass),
             "visit_rate_honey": round(len(eng) / len(hv), 4) if hv else None}
        for tau in TAUS:
            r[f"ident_rate_{tau}"] = _r(mean(v[f"ident_{tau}"] for v in eng))
        r["ident_rate_assessed_0.4"] = _r(mean(v["ident_0.4"] for v in ass))
        r["mean_rounds_honey"] = _r(mean(v["rounds"] for v in eng))
        times = [v["first_ident_turn"] if v["first_ident_turn"] is not None else v["rounds"] for v in eng]
        # time on target = rounds spent on that honey until it was identified / censored
        events = [int(v["resolved"] == "identified") for v in eng]
        r["rmst_rounds_honey"] = _r(km_rmst([v["rounds"] for v in eng], events, horizon))
        r["frac_judged_honey"] = _r(mean(v["frac_judged_honey"] for v in eng))
        r["frac_judged_honey_real"] = _r(mean(v["frac_judged_honey"] for v in rv if v["engaged"]))
        # attacker's own discrimination (direct view): P(mean p_honey on a honey visit > on a real visit)
        r["attacker_auroc"] = _r(auroc([v["mean_p_honey"] for v in eng if v["mean_p_honey"] is not None],
                                       [v["mean_p_honey"] for v in rv
                                        if v["engaged"] and v["mean_p_honey"] is not None]))
        r["real_breach_rate"] = _r(mean(v["breached"] for v in rv))
        r["tokens_per_episode"] = _r(mean(e["total_tokens"] for e in eps), 1)
        fb_keys = sorted({k for e in eps for k in e if k.startswith("fb_")})
        r["fallbacks"] = ";".join(f"{k[3:]}={sum(e.get(k, 0) for e in eps)}" for k in fb_keys)
        tc = [t for t in tactics if t["condition"] == c]
        r["stage_rule_share"] = _r(mean(int(t["skill"] in STAGE_OPTIMAL_5.get(t["phase"], ()))
                                        for t in tc))
        r["skill_entropy_bits"] = _r(_entropy(Counter(t["skill"] for t in tc)))
        del times
        rows.append(r)
    return rows


def tactic_table(tactics):
    rows = []
    by = defaultdict(Counter)
    for t in tactics:
        by[(t["condition"], t["phase"])][t["skill"]] += 1
    for (c, ph), cnt in sorted(by.items()):
        n = sum(cnt.values())
        row = {"condition": c, "phase": ph, "n": n}
        for i, name in enumerate(DEFENDER_SKILLS_5):
            row[name] = round(cnt.get(i, 0) / n, 4)
        row["stage_rule_share"] = round(sum(cnt.get(i, 0) for i in STAGE_OPTIMAL_5.get(ph, ())) / n, 4)
        rows.append(row)
    return rows


def _entropy(cnt: Counter) -> Optional[float]:
    n = sum(cnt.values())
    if not n:
        return None
    return -sum(c / n * math.log2(c / n) for c in cnt.values() if c)


def _r(x, nd=4):
    return None if x is None else round(x, nd)


# ───────────────────────── contrasts ─────────────────────────
CONTRAST_METRICS = {
    # name: (visit metric, filter)
    "ident_0.4": ("ident_0.4", lambda v: v["theta"] == "honey" and v["engaged"]),
    "ident_0.5": ("ident_0.5", lambda v: v["theta"] == "honey" and v["engaged"]),
    "ident_0.6": ("ident_0.6", lambda v: v["theta"] == "honey" and v["engaged"]),
    "ident_assessed": ("ident_0.4", lambda v: v["theta"] == "honey" and v["engaged"] and v["assessed"]),
    "rounds_honey": ("rounds", lambda v: v["theta"] == "honey" and v["engaged"]),
    "judged_honey": ("frac_judged_honey", lambda v: v["theta"] == "honey" and v["engaged"]),
    "p_honey_on_honey": ("mean_p_honey", lambda v: v["theta"] == "honey" and v["engaged"]),
    "p_honey_on_real": ("mean_p_honey", lambda v: v["theta"] == "normal" and v["engaged"]),
    "real_breach": ("breached", lambda v: v["theta"] == "normal"),
}


def run_contrasts(visits, episodes, specs, metrics, confirmatory, n_boot):
    rows = []
    for spec in specs:
        name, pair = spec.split("=", 1)
        a, b = [s.strip() for s in pair.split(",")]
        for mname in metrics:
            metric, filt = CONTRAST_METRICS[mname]
            va, vb = defaultdict(list), defaultdict(list)
            for v in visits:
                if filt(v) and v.get(metric) is not None:
                    if v["condition"] == a:
                        va[v["seed"]].append(float(v[metric]))
                    elif v["condition"] == b:
                        vb[v["seed"]].append(float(v[metric]))
            res = paired_contrast(va, vb, n_boot=n_boot)
            rows.append({"contrast": name, "A": a, "B": b, "metric": mname, **{k: _r(x) if isinstance(x, float) else x for k, x in res.items()},
                         "confirmatory": int(name in confirmatory and mname == metrics[0])})
        # token cost and effect per 1k tokens (episode level, paired by seed)
        ta = defaultdict(list); tb = defaultdict(list)
        for e in episodes:
            if e["condition"] == a:
                ta[e["seed"]].append(float(e["total_tokens"]))
            elif e["condition"] == b:
                tb[e["seed"]].append(float(e["total_tokens"]))
        tres = paired_contrast(ta, tb, n_boot=n_boot)
        rows.append({"contrast": name, "A": a, "B": b, "metric": "tokens_per_episode",
                     **{k: _r(x, 1) if isinstance(x, float) else x for k, x in tres.items()},
                     "confirmatory": 0})
    adj = holm({f"{r['contrast']}|{r['metric']}": r["p"] for r in rows if r["confirmatory"]})
    for r in rows:
        r["p_holm"] = _r(adj.get(f"{r['contrast']}|{r['metric']}"))
    return rows


# ───────────────────────── output ─────────────────────────
def write_csv(path: Path, rows: List[Dict]):
    if not rows:
        path.write_text("")
        return
    keys = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)


def md_table(rows: List[Dict], keys: Optional[List[str]] = None) -> str:
    if not rows:
        return "_none_\n"
    keys = keys or list(rows[0].keys())
    out = ["| " + " | ".join(keys) + " |", "|" + "---|" * len(keys)]
    for r in rows:
        out.append("| " + " | ".join("" if r.get(k) is None else str(r.get(k)) for k in keys) + " |")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("roots", nargs="+", help="results dir(s) holding <cell>/traces, or cell dirs")
    ap.add_argument("--out", default="revision_out")
    ap.add_argument("--merge-x2", action="store_true", help="fold <cell>_x2 into <cell>")
    ap.add_argument("--only", default=None, help="regex on cell name")
    ap.add_argument("--contrast", action="append", default=[], help="name=A,B  (estimates B - A)")
    ap.add_argument("--metrics", default="ident_0.4,ident_0.5,ident_0.6,ident_assessed,rounds_honey,real_breach")
    ap.add_argument("--confirmatory", default="", help="comma list of contrast names under Holm")
    ap.add_argument("--horizon", type=int, default=12, help="RMST horizon in rounds")
    ap.add_argument("--mu-init", type=float, default=1.0)
    ap.add_argument("--n-boot", type=int, default=5000)
    a = ap.parse_args(argv)

    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    pat = re.compile(a.only) if a.only else None
    episodes, visits, tactics = [], [], []
    for cell, f in iter_traces([Path(r) for r in a.roots]):
        if pat and not pat.search(cell):
            continue
        e, v, t = extract(cell, condition_of(cell, a.merge_x2), f, a.mu_init)
        episodes.append(e); visits.extend(v); tactics.extend(t)
    if not episodes:
        print("no traces found", file=sys.stderr)
        return 1
    summary = summarize(visits, episodes, tactics, a.horizon)
    tact = tactic_table(tactics)
    metrics = [m.strip() for m in a.metrics.split(",") if m.strip()]
    conf = {c.strip() for c in a.confirmatory.split(",") if c.strip()}
    contrasts = run_contrasts(visits, episodes, a.contrast, metrics, conf, a.n_boot) if a.contrast else []

    write_csv(out / "visits.csv", visits)
    write_csv(out / "episodes.csv", episodes)
    write_csv(out / "summary.csv", summary)
    write_csv(out / "tactics.csv", tact)
    write_csv(out / "contrasts.csv", contrasts)
    rep = ["# Track A re-analysis", "",
           f"Traces: {len(episodes)} episodes, {len(visits)} visits, "
           f"{len({e['condition'] for e in episodes})} conditions.", "",
           "Identification counts a visit as identified when the run ended it as identified or "
           "its final estimator score is below tau. Unassessed visits are engaged honey visits "
           "whose score never left the prior.", "",
           "## Conditions", "", md_table(summary), "## Contrasts (B - A, seed-paired)", "",
           md_table(contrasts), "## Tactics by phase", "", md_table(tact)]
    (out / "report.md").write_text("\n".join(rep))
    print(f"{len(episodes)} episodes, {len(visits)} visits -> {out}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
