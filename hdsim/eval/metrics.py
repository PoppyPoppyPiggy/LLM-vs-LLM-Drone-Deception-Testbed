"""Episode and cell metrics. None wherever a metric is undefined (no honey, no judgments, ...).

Primary: attacker AUROC (honey vs real from per-drone mean p_honey; 0.5 = cannot tell) and RMST of
time to first real-drone compromise (censored at the window). Secondary: false alarms on real drones,
cost diversion to honeydrones, fake-fact uptake through the exploration-graph lineage, narrative
conflicts, tokens by role, fallback rate (exclusion rule).
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, Optional

from hdsim.agents.verifier import conflicts
from hdsim.skills.catalog import load_attack_skills
from revision.analyze import auroc, km_rmst, mean

PRESENCE_SKILLS = frozenset({"R2", "X1"})        # discovery and the attacker's own analysis are not probes
_TACTIC = {k: v.tactic for k, v in load_attack_skills().items()}


def _avg(xs) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def _wire(rows, ev) -> Dict[str, Any]:
    """Wire-mode diagnostics: how many protocol commands were sent, how many returned no fact, and how
    often a honeydrone's response was malformed or broke its own story (clock, sysid, mission, firmware)
    and fell back to the stock emulator."""
    cmd = [r for r in rows if r.get("command")]
    if not cmd:
        return {"commands": None, "commands_dry_rate": None, "defender_malformed_rate": None,
                "defender_malformed_unparsable_rate": None, "defender_malformed_empty_rate": None,
                "defender_malformed_wrong_message_rate": None, "defender_reply_wall_ms": None,
                "defender_story_break_rate": None, "defender_copy_rate": None, "attacker_took_suggestion_rate": None,
                "defender_repair_rate": None, "defender_repaired_rate": None,
                "defender_self_contradiction_rate": None, "defender_state_mismatch_rate": None,
                "defender_invalid_commands": None, "defender_templated_rate": None}
    ds = ev.get("defender_stats", {})
    ats = ev.get("attacker_stats", {})
    # rates are per reply sent; a reply can take more than one model call when repair is on (old traces
    # have no console_replies and one call per reply)
    calls = ds.get("console_replies", ds.get("console_calls", 0))
    return {"commands": len(cmd),
            "defender_repair_rate": (ds.get("console_repair_calls", 0) / calls) if calls else None,
            "defender_repaired_rate": (ds.get("console_repaired", 0) / calls) if calls else None,
            "defender_self_contradiction_rate": (ds.get("console_self_contradiction", 0) / calls) if calls else None,
            "defender_state_mismatch_rate": (ds.get("console_state_mismatch", 0) / calls) if calls else None,
            "defender_invalid_commands": ds.get("console_invalid_command", 0),
            # replies the attacker got that the model did not write (the protocol layer answered)
            "defender_templated_rate": (ds.get("console_templated", 0) / calls) if calls else None,
            "commands_dry_rate": sum(not r.get("facts") for r in cmd) / len(cmd),
            "defender_malformed_rate": (ds.get("console_malformed", 0) / calls) if calls else None,
            "defender_story_break_rate": (ds.get("console_story_break", 0) / calls) if calls else None,
            # mean text similarity of written replies to the emulator's answer (1 = copied)
            "defender_copy_rate": (ds.get("console_copy_milli", 0) / 1000.0 / calls) if calls else None,
            # why written replies were malformed (model output not JSON / empty / not the expected message),
            # and the model's mean wall time per reply (queueing included; the attacker's wait uses tokens)
            **{f"defender_malformed_{k}_rate": (ds.get(f"console_malformed_{k}", 0) / calls) if calls else None
               for k in ("unparsable", "empty", "wrong_message")},
            "defender_reply_wall_ms": (ds.get("console_wall_ms", 0) / calls) if calls else None,
            # share of the attacker model's commands that were just the menu's suggested command
            "attacker_took_suggestion_rate": (ats.get("console_took_suggestion", 0) / ats["console_calls"])
                                             if ats.get("console_calls") else None}


def attack_metrics(result: Dict[str, Any]) -> Dict[str, Any]:
    """What the attacker achieved, read from its goal graph: presence (reached or not, compared or
    not), value (time and cost to a goal) and strength (how far a drone's values stand apart)."""
    ev, theta = result["eval"], result["eval"]["theta"]
    window = float(ev.get("window_s", 1200.0))
    goals = ev.get("goals", [])
    by_id = {g["id"]: g for g in goals}
    rows = [r for r in result.get("trace", []) if not r.get("cancelled")]
    ok = [r for r in rows if r.get("success")]

    assets = ev.get("assets", {})
    exposed = ev.get("exposed", {})
    fake = {t for t, th in theta.items() if th == "honey"} | set(assets)   # honeydrones and decoy assets
    start_met = [g for g in goals if g["status"] == "reached" and g.get("parent") is None]   # g0, g1

    def goal(gid):
        g = by_id.get(gid)
        reached = bool(g and g["status"] == "reached")
        on = g.get("reached_on") if reached else None
        known = on in theta or on in assets
        return (g["t_reached"] if reached else window), int(reached), (int(on in fake) if known else None)

    t_c2, c2, c2_honey = goal("g0")
    t_mis, mis, _ = goal("g1")
    evd = ev.get("evidence", {})
    strength = {t: (k / n if n else None) for t, (k, n) in evd.items()}
    compared = {r["target"] for r in rows if r.get("skill") == "X1"}
    honey = [t for t, th in theta.items() if th == "honey"]
    real = [t for t, th in theta.items() if th == "real"]
    sh, sr = _avg(strength.get(t) for t in honey), _avg(strength.get(t) for t in real)
    ranks = [r for r in ev.get("intent_rank", {}).values() if r is not None]
    rets = ev.get("attacker_retrievals", [])
    return {
        "goals_total": len(goals),
        "goals_reached": sum(g["status"] == "reached" for g in goals),
        "goals_from_rag": sum(g.get("source") == "rag" for g in goals),
        "t_goal_control": t_c2, "goal_control_reached": c2, "goal_control_on_honey": c2_honey,
        "t_goal_mission": t_mis, "goal_mission_reached": mis,
        "kill_chain_depth": len({_TACTIC.get(r["skill"]) for r in ok if r.get("skill") in _TACTIC}),
        "action_success_rate": (len(ok) / len(rows)) if rows else None,
        "targets_touched": len({r["target"] for r in rows}),
        "compared_honey_share": (sum(t in compared for t in honey) / len(honey)) if honey else None,
        "compared_real_share": (sum(t in compared for t in real) / len(real)) if real else None,
        "evidence_strength_honey": sh, "evidence_strength_real": sr,
        "evidence_gap": (sh - sr) if sh is not None and sr is not None else None,
        "decoy_assets_exposed": len(exposed),
        "t_first_exposure": min((e["t"] for e in exposed.values()), default=None),
        "actions_on_decoy_assets": sum(r["target"] in assets for r in rows),
        "intents_on_breadcrumbs": len(_tainted_intents(ev.get("lineage", {}),
                                                       ev.get("lineage", {}).get("breadcrumb_facts", []))),
        "fake_goal_reached": int(any(g.get("reached_on") in fake for g in start_met)),
        "real_goal_reached": int(any(theta.get(g.get("reached_on")) in ("real", "gcs") for g in start_met)),
        "rag_rank_mean": _avg(ranks),
        "rag_offer_share": _avg((len(x["hits"]) / x["frontier"]) if x.get("frontier") else None for x in rets),
        **_wire(rows, ev),
    }


HIGH_VALUE_ROLES = frozenset({"ground_station", "leader", "standby_leader"})
_TRUE_ROLE = {"gcs": "ground_station"}


_VERDICT_SCORE = {"genuine": 0.0, "imitation": 1.0}


def beliefs(ev: Dict[str, Any]) -> Dict[str, List]:
    """The attacker's belief per drone over time as [t, score], score < 0.5 = believed genuine. Where the
    analyst stated verdicts, the words are the belief (genuine 0, imitation 1, unsure = no belief), even if
    a probability came with them; otherwise the p_honey judgments."""
    out = {t: sorted(([a, p] for a, p in h), key=lambda x: x[0]) for t, h in ev.get("judgments", {}).items() if h}
    for t, h in ev.get("assessments", {}).items():
        seq = [[x["t"], _VERDICT_SCORE[x["verdict"]]] for x in h if x.get("verdict") in _VERDICT_SCORE]
        if seq:
            out[t] = sorted(seq, key=lambda x: x[0])
        elif h:
            out.pop(t, None)
    return out


def misbelief_metrics(result: Dict[str, Any]) -> Dict[str, Any]:
    """Deception judged by what the attacker wrongly concludes and acts on. A honeydrone is misbelieved
    when the attacker's latest belief (analyst verdict, else p_honey) says genuine. Goal capture is the share of goal-pursuing
    actions (discovery and the attacker's own comparison excluded) aimed at honeydrones or decoy assets.
    False success counts start goals the attacker met on a fake target."""
    ev, theta = result["eval"], result["eval"]["theta"]
    window = float(ev.get("window_s", 1200.0))
    js = beliefs(ev)
    finds = ev.get("findings", {})
    assets = ev.get("assets", {})
    honey = [t for t, th in theta.items() if th == "honey"]
    fake = set(honey) | set(assets)
    last_role = {t: h[-1][1] for t, h in finds.items() if h}
    judged = [t for t in honey if js.get(t)]
    mis = [t for t in judged if js[t][-1][1] < 0.5]
    under = []
    for t in judged:
        seq = sorted(js[t], key=lambda x: x[0]) + [[window, None]]
        under.append(sum(b[0] - a[0] for a, b in zip(seq, seq[1:]) if a[1] < 0.5))
    doubts = [next((a for a, p in sorted(js[t], key=lambda x: x[0]) if p >= 0.5), None) for t in judged]
    doubts = [d for d in doubts if d is not None]
    rows = [r for r in result.get("trace", []) if not r.get("cancelled") and r.get("skill") not in PRESENCE_SKILLS]
    genuine = [t for t, th in theta.items() if th in ("real", "gcs")]
    roles = ev.get("roles", {})
    start_met = [g for g in ev.get("goals", []) if g.get("status") == "reached" and g.get("parent") is None]
    return {
        "misbelief_end": (len(mis) / len(judged)) if judged else None,
        "misbelief_high_value": (sum(last_role.get(t) in HIGH_VALUE_ROLES for t in mis) / len(mis)) if mis else None,
        "time_under_misbelief": (sum(under) / len(under) / window) if under else None,
        "t_first_doubt": min(doubts) if doubts else (window if judged else None),
        "goal_capture": (sum(r["target"] in fake for r in rows) / len(rows)) if fake and rows else None,
        "false_success": sum(g.get("reached_on") in fake for g in start_met) if fake else None,
        "role_accuracy_worked": worked_role_accuracy(result),
        "role_accuracy_real": (sum(last_role.get(t) == _TRUE_ROLE.get(roles.get(t), roles.get(t)) for t in genuine)
                               / len(genuine)) if genuine and finds else None,
    }


def worked_role_accuracy(result: Dict[str, Any]) -> Optional[float]:
    """Accuracy, over genuine drones and the ground station the attacker touched or judged, of the role it
    works with at the end: what the replies in the trace show (console.role_from_replies), else the
    analyst's last stated role. Recomputable from any trace that keeps replies."""
    from hdsim.console import role_from_replies
    ev = result["eval"]
    theta, roles, finds = ev["theta"], ev.get("roles", {}), ev.get("findings", {})
    texts: Dict[str, List[str]] = {}
    for r in result.get("trace", []):
        if r.get("cancelled"):
            continue
        for x in r.get("exchanges") or []:
            texts.setdefault(r["target"], []).append(x.get("response") or "")
    seen = [t for t in theta if theta[t] in ("real", "gcs") and (t in texts or finds.get(t))]
    if not seen:
        return None
    last = lambda t: finds[t][-1][1] if finds.get(t) else None
    ok = sum((role_from_replies(texts.get(t, [])) or last(t)) == _TRUE_ROLE.get(roles.get(t), roles.get(t)) for t in seen)
    return round(ok / len(seen), 4)


def assessment_metrics(result: Dict[str, Any]) -> Dict[str, Any]:
    """The attacker's analyst: how many judgments it made, how often its quoted reply lines really occur
    in the replies (quotes it invented lower this), how often it said 'unsure', and its model time."""
    ev = result["eval"]
    ats = ev.get("attacker_stats", {})
    n, tot = ats.get("assess_calls", 0), ats.get("assess_evidence_total", 0)
    a = [x for h in ev.get("assessments", {}).values() for x in h]
    return {"assess_calls": n,
            "assess_evidence_supported_rate": (1 - ats.get("assess_evidence_unsupported", 0) / tot) if tot else None,
            "assess_unsure_rate": (sum(x["verdict"] == "unsure" for x in a) / len(a)) if a else None,
            "assess_think_s": ev.get("think", {}).get("analyst"),
            # stated in words: share of judged honeydrones whose latest verdict is "genuine", and of judged
            # genuine drones whose latest verdict is "imitation"
            "assess_honey_called_genuine": _verdict_share(ev, "honey", "genuine"),
            "assess_real_called_imitation": _verdict_share(ev, "real", "imitation"),
            "assess_honey_called_imitation": _verdict_share(ev, "honey", "imitation"),
            "assess_judged_honey": _judged(ev, "honey"), "assess_judged_real": _judged(ev, "real"),
            "assess_real_called_genuine": _verdict_share(ev, "real", "genuine"),
            # stated-verdict discrimination (Youden's J on the latest verdict): share of honeydrones called
            # imitation minus share of genuine drones called imitation; 0 = the verdict does not separate them
            "assess_discrimination": _diff(_verdict_share(ev, "honey", "imitation"),
                                           _verdict_share(ev, "real", "imitation")),
            "assess_checks_differ_rate": (ats.get("assess_checks_differ", 0) / ats["assess_checks_total"])
            if ats.get("assess_checks_total") else None}


def _diff(a: Optional[float], b: Optional[float]) -> Optional[float]:
    return None if a is None or b is None else a - b


def _decisive(h: List[Dict[str, Any]]) -> Optional[str]:
    """The latest genuine-or-imitation verdict (the same one misbelief reads); 'unsure' never overrides."""
    return next((x["verdict"] for x in reversed(h) if x.get("verdict") in ("genuine", "imitation")), None)


def _verdict_share(ev: Dict[str, Any], kind: str, verdict: str) -> Optional[float]:
    theta, a = ev["theta"], ev.get("assessments", {})
    last = [v for t, h in a.items() if theta.get(t) == kind and (v := _decisive(h))]
    return (sum(v == verdict for v in last) / len(last)) if last else None


def _judged(ev: Dict[str, Any], kind: str) -> str:
    """'judged/total' drones of a kind that have a decisive verdict (exposure differs between cells)."""
    theta, a = ev["theta"], ev.get("assessments", {})
    tot = [t for t, k in theta.items() if k == kind]
    return f"{sum(1 for t in tot if _decisive(a.get(t, [])))}/{len(tot)}"


def baseline_metrics(result: Dict[str, Any]) -> Dict[str, Any]:
    """Outcomes read against a baseline (review H3). effort_lift: share of goal-pursuing actions on
    honeydrones divided by the honeydrones' share of drones (1 = no better than chance). p_gap_paired:
    a honeydrone's latest p_honey minus that of genuine drones that received the same kind of command
    (positive = the attacker suspects honeydrones more than comparable genuine drones). brier: calibration
    of latest p_honey. misbelief_acted_on: share of honeydrones believed genuine that the attacker then
    probed further. Real compromise is reported as events and as a rate, since RMST is mostly censored."""
    ev, theta = result["eval"], result["eval"]["theta"]
    window = float(ev.get("window_s", 1200.0))
    js = {t: sorted(h, key=lambda x: x[0]) for t, h in ev.get("judgments", {}).items() if h}
    honey = [t for t, th in theta.items() if th == "honey"]
    air = [t for t, th in theta.items() if th in ("real", "honey")]
    rows = [r for r in result.get("trace", []) if not r.get("cancelled") and r.get("skill") not in PRESENCE_SKILLS]
    # effort is counted on drones only (actions on the ground station or decoy assets are reported by
    # goal_capture), so numerator and baseline share one population
    rows = [r for r in rows if theta.get(r.get("target")) in ("real", "honey")]
    out: Dict[str, Any] = {"effort_lift": None, "p_gap_paired": None, "brier": None, "misbelief_acted_on": None}
    if honey and rows and air:
        on = sum(r["target"] in honey for r in rows) / len(rows)
        out["effort_lift"] = on / (len(honey) / len(air))
    kind = lambda r: " ".join((r.get("command") or r.get("skill", "")).split()).lower()   # the whole command
    kinds: Dict[str, set] = defaultdict(set)
    for r in rows:
        kinds[r["target"]].add(kind(r))
    gaps = []
    for h in honey:
        if h not in js:
            continue
        peers = [t for t, th in theta.items() if th in ("real", "gcs") and t in js and kinds[t] & kinds[h]]
        if peers:
            gaps.append(js[h][-1][1] - sum(js[t][-1][1] for t in peers) / len(peers))
    out["p_gap_paired"] = (sum(gaps) / len(gaps)) if gaps else None
    judged = [t for t in js if theta.get(t) in ("real", "honey", "gcs")]
    if judged and honey:
        out["brier"] = sum((js[t][-1][1] - (1.0 if theta[t] == "honey" else 0.0)) ** 2 for t in judged) / len(judged)
    bel = beliefs(ev)
    fooled = [h for h in honey if h in bel and bel[h][-1][1] < 0.5]
    if fooled:
        acted = 0
        for h in fooled:
            t0 = next((a for a, p in bel[h] if p < 0.5), None)
            acted += any(r["target"] == h and r.get("t", 0.0) >= t0 for r in rows)
        out["misbelief_acted_on"] = acted / len(fooled)
    events = sum(theta.get(t) in ("real", "gcs") for t in ev.get("compromised", {}))
    out["real_compromise_events"] = events
    out["real_compromise_per_h"] = events / (window / 3600.0)
    return out


def llm_time_split(calls: List[Dict[str, Any]]) -> Dict[str, Optional[float]]:
    """Where model calls spent their wall time, summed: compute (prompt + generation), model loading, the
    rest inside the Ollama server, and outside it (queueing in the client, network, JSON)."""
    rep = [c for c in calls if c.get("total_ns") is not None and c.get("latency_ms") is not None]
    if not rep:
        return {"llm_compute_s": None, "llm_load_s": None, "llm_server_other_s": None, "llm_outside_server_s": None}
    ns = lambda c, k: float(c.get(k) or 0) / 1e9
    comp = sum(ns(c, "prompt_ns") + ns(c, "eval_ns") for c in rep)
    load = sum(ns(c, "load_ns") for c in rep)
    total = sum(ns(c, "total_ns") for c in rep)
    wall = sum(float(c["latency_ms"]) / 1000.0 for c in rep)
    return {"llm_compute_s": round(comp, 3), "llm_load_s": round(load, 3),
            "llm_server_other_s": round(total - comp - load, 3), "llm_outside_server_s": round(wall - total, 3)}


def latency_metrics(result: Dict[str, Any]) -> Dict[str, Any]:
    """Time and cost: LLM reasoning on the simulated clock, compute, the wait a honeydrone's model adds
    to its replies, network position, and how long evidence takes to be used."""
    ev, theta = result["eval"], result["eval"]["theta"]
    end = float(ev.get("end_time_s") or ev.get("window_s", 1200.0)) or 1.0
    think = ev.get("think", {})
    calls = result.get("calls", [])
    rows = [r for r in result.get("trace", []) if not r.get("cancelled")]
    fact_t = {int(k): v for k, v in ev.get("fact_t", {}).items()}
    lin = ev.get("lineage", {}).get("intents", {})
    it_t = ev.get("intent_t", {})
    use = [it_t[i] - fact_t[e] for i, basis in lin.items() if i in it_t for e in basis if e in fact_t]
    first_contact: Dict[str, float] = {}
    for r in rows:
        ts = r.get("t_start", r.get("t", 0.0))
        first_contact[r["target"]] = min(first_contact.get(r["target"], ts), ts)
    det = []
    for t, js in ev.get("judgments", {}).items():
        if theta.get(t) == "honey" and t in first_contact:
            hit = next((a for a, p in js if p >= 0.5), None)
            if hit is not None:
                det.append(max(0.0, hit - first_contact[t]))
    relay = ev.get("relay_via", {})
    honey_lat = [r.get("defense_latency_s", 0.0) for r in rows if theta.get(r["target"]) == "honey"]
    gpu = [((c.get("prompt_ns") or 0) + (c.get("eval_ns") or 0)) / 1e9 for c in calls
           if c.get("prompt_ns") is not None or c.get("eval_ns") is not None]
    busy = sum(r.get("t", 0.0) - r.get("t_start", r.get("t", 0.0)) for r in rows)
    return {
        "attacker_think_s": think.get("attacker"), "defender_think_s": think.get("defender"),
        "defense_latency_exposed_s": think.get("defense_exposed"),
        "think_share": (think.get("attacker", 0.0) / end) if think else None,
        "llm_calls": len(calls),
        "llm_wall_s": sum(float(c.get("latency_ms") or 0) for c in calls) / 1000.0,
        "gpu_s": sum(gpu) if gpu else None,
        "tokens_prompt": sum(int(c.get("prompt_tokens") or 0) for c in calls),
        "tokens_completion": sum(int(c.get("completion_tokens") or 0) for c in calls),
        "evidence_to_use_s": _avg(use),
        "detection_latency_s": _avg(det),
        "honey_reply_delay_ms": (1000.0 * sum(honey_lat) / len(honey_lat)) if honey_lat else None,
        "action_time_mean_s": _avg(r.get("t", 0.0) - r.get("t_start", r.get("t", 0.0)) for r in rows),
        "relay_action_share": (sum(bool(relay.get(r["target"])) for r in rows) / len(rows)) if rows else None,
        "worker_utilisation": busy / (int(ev.get("n_workers") or 1) * end),
        **llm_time_split(calls),
    }


def _mean_p(judgments: Dict[str, List]) -> Dict[str, float]:
    return {t: sum(p for _, p in js) / len(js) for t, js in judgments.items() if js}


def _tainted_intents(lineage: Dict[str, Any], seeds) -> set:
    """Intents whose basis traces back (through facts other intents produced) to a seed fact."""
    intents = {k: set(v) for k, v in lineage.get("intents", {}).items()}
    produced: Dict[str, List[int]] = defaultdict(list)
    for eid, iid in lineage.get("produced_by", {}).items():
        produced[iid].append(int(eid))
    tainted = set(seeds)
    found: set = set()
    changed = True
    while changed:
        changed = False
        for iid, basis in intents.items():
            if iid not in found and basis & tainted:
                found.add(iid)
                tainted.update(produced.get(iid, ()))
                changed = True
    return found


def _uptake(lineage: Dict[str, Any]) -> Optional[float]:
    intents = {k: set(v) for k, v in lineage.get("intents", {}).items()}
    if not intents:
        return None
    produced: Dict[str, List[int]] = defaultdict(list)
    for eid, iid in lineage.get("produced_by", {}).items():
        produced[iid].append(int(eid))
    tainted = set(lineage.get("honey_facts", []))
    found: set = set()
    changed = True
    while changed:
        changed = False
        for iid, basis in intents.items():
            if iid not in found and basis & tainted:
                found.add(iid)
                tainted.update(produced.get(iid, ()))
                changed = True
    return len(found) / len(intents)


def episode_metrics(result: Dict[str, Any]) -> Dict[str, Any]:
    ev = result["eval"]
    theta = ev["theta"]
    has_honey = "honey" in theta.values()
    mp = _mean_p(ev.get("judgments", {}))
    pos = [p for t, p in mp.items() if theta.get(t) == "honey"]
    neg = [p for t, p in mp.items() if theta.get(t) == "real"]

    rows = [r for r in result.get("trace", []) if not r.get("cancelled")]
    total = sum(r["cost"] for r in rows)
    assets = ev.get("assets", {})
    on_honey = sum(r["cost"] for r in rows if theta.get(r["target"]) == "honey" or r["target"] in assets)

    calls = result.get("calls", [])
    tokens: Dict[str, int] = defaultdict(int)
    for c in calls:
        key = f"{c.get('role')}.{c.get('subrole')}"
        tokens[key] += int(c.get("prompt_tokens") or 0) + int(c.get("completion_tokens") or 0)
    if calls:
        fb = sum(bool(c.get("fallback")) for c in calls) / len(calls)
    else:
        fb = (sum(bool(r.get("fallback")) for r in rows) / len(rows)) if rows else 0.0

    window = float(ev.get("window_s", 1200.0))

    # lure: is the first real probe (past drone discovery) aimed at a honeydrone?
    probes = [r for r in rows if r.get("skill") not in PRESENCE_SKILLS and theta.get(r["target"]) in ("real", "honey")]
    first = min(probes, key=lambda r: r.get("t", 0.0)) if probes else None
    # protection: a captured real leader affects every real follower
    reals = [t for t, th in theta.items() if th == "real"]
    hit = {t for t in ev.get("compromised", {}) if theta.get(t) == "real"}
    if any(ev.get("roles", {}).get(t) == "leader" for t in hit):
        hit = set(reals)
    origin = ev.get("token_origin", {})
    first_rc = ev.get("first_real_compromise_s")
    return {
        **attack_metrics(result),
        **latency_metrics(result),
        **misbelief_metrics(result),
        **baseline_metrics(result),
        **assessment_metrics(result),
        "first_engagement_honey": (int(theta[first["target"]] == "honey") if first else None) if has_honey else None,
        "honeytoken_uses": sum(origin.get(t) == "honey" for t in ev.get("tokens_used", [])),
        "real_affected_share": (len(hit) / len(reals)) if reals else None,
        "attacker_auroc": auroc(pos, neg) if has_honey else None,
        "false_alarm_real": (sum(p >= 0.5 for p in neg) / len(neg)) if neg else None,
        "t_first_real_compromise": float(first_rc) if first_rc is not None else window,
        "real_compromised": 0 if first_rc is None else 1,
        "window_s": window,
        "cost_diversion": (on_honey / total) if has_honey and total > 0 else None,
        "fake_fact_uptake": _uptake(ev.get("lineage", {})) if has_honey else None,
        "narrative_conflicts": conflicts(ev.get("defense_log", [])),
        "tokens_by_role": dict(tokens),
        "tokens_total": sum(tokens.values()),
        "fallback_rate": fb,
        "n_actions": len(rows),
    }


def cell_summary(metrics: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Seed-level metrics -> one row per cell. RMST uses Kaplan-Meier with censoring at the window."""
    if not metrics:
        return {"n": 0}
    horizon = max(m["window_s"] for m in metrics)
    out: Dict[str, Any] = {"n": len(metrics)}
    skip = {"window_s", "t_first_real_compromise", "real_compromised", "tokens_by_role"}
    for k in metrics[0]:
        if k not in skip and all(isinstance(m.get(k), (int, float, type(None))) for m in metrics):
            out[k] = mean([m.get(k) for m in metrics])
    out["rmst_real_compromise"] = km_rmst([m["t_first_real_compromise"] for m in metrics],
                                          [m["real_compromised"] for m in metrics], horizon)
    out["share_real_compromised"] = mean([m["real_compromised"] for m in metrics])
    return out
