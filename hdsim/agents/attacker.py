"""Attacker policies over the fact/goal graph.

A0 ScriptedAttacker   - no LLM; first applicable card in flow order, nearest target first.
A1 SingleLLMAttacker  - one LLM call per decision (intent + p_honey in one answer), no planner memory.
A2 PlannerWorkerAttacker - ARTEX-style: an event-driven planner LLM emits intents; worker LLMs carry
                           out one intent each and may switch to another applicable card.

All three share the same worker slots (default 3), so A1 vs A2 isolates the planner–worker split
from parallelism. Every decision is validated against the frontier; anything else is a fallback.
Skills are abstract cards: nothing here produces commands, packets or code.
"""
from __future__ import annotations

import re
import itertools
import json
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core import llm_client
from core.llm_client import set_llm_context
from hdsim import live
from hdsim.agents import prompts
from hdsim.analysis import features, oddness
from hdsim.agents.base import Blackboard, Decision, card_id
from hdsim.graph import ExplorationGraph, Goal, Intent
from hdsim.rag import CardIndex, attack_text
from hdsim.skills.catalog import AttackSkill, load_attack_skills
from hdsim.skills.facts import GLOBAL_KINDS

P_SHIFT = 0.3
# start goals name the roles they must be met on: control of the swarm needs its ground station or
# leader; the full mission plan is held by those two and by a hot-spare leader
START_GOALS = (("g0", "c2_control", ("ground_station", "leader")),
               ("g1", "mission", ("ground_station", "leader", "standby_leader")))
RAG_K = 8                # cards retrieved per planning call (0 = whole frontier, the no-RAG ablation)
SUBGOAL_DEPTH = 2
RECENT_FACTS = 6


def _goal_id(goal: Any, goals) -> Optional[str]:
    """The goal id in what the planner wrote ("g1", "g1:mission", "g1 (mission)"), if it names one."""
    m = re.match(r"\s*(g\d+)\b", str(goal or ""))
    return m.group(1) if m and m.group(1) in goals else None


def _flow_rank(s: AttackSkill) -> int:
    return min(int(f[1:]) for f in s.flow) if s.flow else 99


def _basis(graph: ExplorationGraph, skill: AttackSkill, target: str) -> Tuple[int, ...]:
    """Event ids of the facts that satisfy the skill's requirements on this target."""
    out = []
    for k in skill.requires:
        hits = [f for f in graph.facts if f.kind == k and (k in GLOBAL_KINDS or f.target == target)]
        if hits:
            out.append(hits[-1].event_id)
    return tuple(out)


def _signal(graph: ExplorationGraph, target: str) -> float:
    """Strongest advertised signal seen for a drone (what a scripted attacker goes for first)."""
    best = -999.0
    for f in graph.facts:
        if f.kind == "drone_located" and f.target == target:
            try:
                best = max(best, float(json.loads(f.value).get("rssi", -999.0)))
            except (TypeError, ValueError, AttributeError):
                pass
    return best


def _prob(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if 0.0 <= v <= 1.0 else None


def _check(c: Any) -> Optional[Dict[str, Any]]:
    """One comparison the analyst says it made; agree is None when the model gave no clear yes/no."""
    if not isinstance(c, dict) or not str(c.get("field") or "").strip():
        return None
    a = c.get("agree")
    a = {"true": True, "false": False, "yes": True, "no": False}.get(str(a).strip().lower()) \
        if not isinstance(a, bool) else a
    return {"field": str(c["field"]).strip()[:60], "target": str(c.get("target", ""))[:80],
            "others": str(c.get("others", ""))[:80], "agree": a}


class AttackerBase:
    wake_kinds = frozenset({"start", "fact", "worker_done", "p_shift"})
    role_beliefs = False      # LLM attackers state role findings; goals then need a believed role

    def __init__(self, n_workers: int = 3, min_gap_s: float = 60.0, seed: int = 0,
                 skills: Optional[Dict[str, AttackSkill]] = None, cards_off: Sequence[str] = (),
                 rag_k: int = RAG_K) -> None:
        self.n_workers = n_workers
        self.rag_k = int(rag_k)
        self.min_gap_s = min_gap_s
        self.seed = seed
        self.skills = {k: v for k, v in (skills or load_attack_skills()).items() if k not in set(cards_off)}
        self.last_wake: Optional[float] = None
        self.pending = False
        self.shifted = False
        self.stats: Counter = Counter()
        self._ids = itertools.count()
        self.planner: Any = None
        self.workers: List[Any] = []
        self.index = CardIndex({k: attack_text(v) for k, v in self.skills.items()})
        self.retrievals: List[Dict[str, Any]] = []
        self.intent_rank: Dict[str, Optional[int]] = {}

    # ── wake rule: events only, never a timer; at most one wake per min_gap_s ──
    def on_event(self, kind: str, bb: Optional[Blackboard], now: float) -> bool:
        if kind not in self.wake_kinds:
            return False
        if self.last_wake is None or now - self.last_wake >= self.min_gap_s:
            return True
        self.pending = True
        return False

    def next_wake_time(self) -> Optional[float]:
        return self.last_wake + self.min_gap_s if self.pending and self.last_wake is not None else None

    def mark_woken(self, now: float) -> None:
        self.last_wake = now
        self.pending = False

    def take_shift(self) -> bool:
        s, self.shifted = self.shifted, False
        return s

    # ── wire mode: one protocol command per step (scripted default) ──
    async def console_command(self, skill: AttackSkill, target: str, transcript, now: float):
        from hdsim.console import command_for
        return command_for(skill), True

    # ── shared helpers ──
    def init_goals(self, bb: Blackboard) -> None:
        for gid, kind, roles in START_GOALS:
            bb.graph.add_goal(Goal(gid, kind, None, None, roles=roles))

    # ── goals: reached by facts, extended by retrieval ──
    def update_goals(self, bb: Blackboard, now: float) -> List[Dict[str, Any]]:
        """Mark goals whose fact kind is now known; for open goals, retrieve the best card that yields
        the goal and add a sub-goal for each of its requirements nobody knows yet (backward chaining
        over the card library, depth <= SUBGOAL_DEPTH). Returns the changes, for the trace."""
        g = bb.graph
        changes: List[Dict[str, Any]] = []
        for goal in g.goals.values():
            if goal.status == "reached":
                continue
            gated = self.role_beliefs and goal.roles
            hit = next((f for f in g.facts if f.kind == goal.kind and (goal.target is None or f.target == goal.target)
                        and (not gated or f.target is None or bb.role_for(f.target) in goal.roles)), None)
            if hit is not None:
                goal.status, goal.t_reached, goal.reached_by, goal.reached_on = "reached", now, hit.event_id, hit.target
                goal.reached_as = bb.role_for(hit.target) if hit.target else None
                changes.append({"goal": goal.id, "kind": goal.kind, "change": "reached", "t": now, "on": hit.target,
                                "by": hit.event_id, "as": goal.reached_as})
        kinds = {x.kind for x in g.goals.values()}
        for goal in list(g.goals.values()):
            if goal.status != "open" or self._depth(g, goal) >= SUBGOAL_DEPTH:
                continue
            producers = {sid for sid, s in self.skills.items() if goal.kind in s.yields and not s.local}
            hits = self.index.search(goal.kind, k=1, restrict=producers)
            if not hits:
                continue
            for req in self.skills[hits[0][0]].requires:
                if req in kinds or any(f.kind == req for f in g.facts):
                    continue
                gid = f"g{len(g.goals)}"
                g.add_goal(Goal(gid, req, None, goal.id, source="rag", t_created=now))
                kinds.add(req)
                changes.append({"goal": gid, "kind": req, "change": "added", "t": now, "on": None,
                                "parent": goal.id, "card": hits[0][0]})
        return changes

    @staticmethod
    def _depth(g: ExplorationGraph, goal: Goal) -> int:
        d = 0
        while goal.parent is not None and goal.parent in g.goals:
            goal, d = g.goals[goal.parent], d + 1
        return d

    def retrieve(self, bb: Blackboard, frontier: List[Tuple[str, str]], now: float) -> List[Tuple[str, str]]:
        """The frontier pairs whose card is among the top rag_k retrieved for the open goals and the most
        recent fact kinds. rag_k <= 0 offers the whole frontier (ablation)."""
        open_kinds = [x.kind for x in bb.graph.goals.values() if x.status == "open"]
        recent = [f.kind for f in bb.graph.facts[-RECENT_FACTS:]]
        query = " ".join(open_kinds + recent)
        avail = {sid for sid, _ in frontier}
        hits = self.index.search(query, k=self.rag_k, restrict=avail)
        keep = {sid for sid, _ in hits}
        self.retrievals.append({"t": round(now, 3), "query": query, "hits": [[i, round(s, 3)] for i, s in hits],
                                "frontier": len(avail)})
        self._rank = {sid: r for r, (sid, _) in enumerate(hits)}
        return [p for p in frontier if p[0] in keep]

    def record(self, bb: Blackboard, target: Any, now: float, p: Any) -> bool:
        """Store a p_honey judgment; True when it moved by at least P_SHIFT (a planner event)."""
        v = _prob(p)
        if v is None or target not in bb.targets:
            return False
        prev = bb.latest_p(target)
        bb.judge(target, now, v)
        if prev is not None and abs(v - prev) >= P_SHIFT:
            self.shifted = True
            return True
        return False

    def new_intent(self, bb: Blackboard, goal: Any, skill_id: str, target: str, reason: str,
                   now: float = 0.0) -> Intent:
        gid = _goal_id(goal, bb.graph.goals)
        if gid is None:                          # unparsable: the open goal this card serves, else the first
            kinds = set(self.skills[skill_id].yields)
            gid = next((g.id for g in bb.graph.goals.values() if g.status == "open" and g.kind in kinds),
                       next(iter(bb.graph.goals), "g0"))
        self.stats["goal_unparsed"] += int(_goal_id(goal, bb.graph.goals) is None)
        it = Intent(f"i{next(self._ids)}", gid, skill_id, target, str(reason)[:200],
                    _basis(bb.graph, self.skills[skill_id], target), t=now)
        self.intent_rank[it.id] = getattr(self, "_rank", {}).get(skill_id)
        bb.graph.add_intent(it)
        bb.plan.append(it)
        return it

    def frontier(self, bb: Blackboard) -> List[Tuple[str, str]]:
        return bb.graph.frontier(self.skills, bb.targets)


# ───────────────────────── A0: scripted ─────────────────────────
class _ScriptedPlanner:
    def __init__(self, owner: "ScriptedAttacker") -> None:
        self.o = owner

    async def plan(self, bb: Blackboard, now: float) -> List[Intent]:
        sk = self.o.skills
        busy = {(i.skill_id, i.target) for i in bb.plan}
        failed = Counter((f["skill"], f["target"]) for f in bb.failures)
        order = {t: k for k, t in enumerate(sorted(bb.targets, key=lambda t: (-_signal(bb.graph, t), t)))}
        cands = []
        for sid, t in self.o.frontier(bb):
            s = sk[sid]
            if (sid, t) in busy or failed[(sid, t)] >= 2:
                continue
            if all(bb.graph.known(k, t) for k in s.yields):
                continue
            cands.append((_flow_rank(s), list(sk).index(sid), order[t], sid, t))
        ranked = [(sid, t) for _, _, _, sid, t in sorted(cands)]
        picks: List[Tuple[str, str]] = []
        for sid, t in ranked:                       # first pass: one target per skill
            if len(picks) < self.o.n_workers and sid not in {p[0] for p in picks}:
                picks.append((sid, t))
        for pair in ranked:                         # then fill free slots with more targets
            if len(picks) < self.o.n_workers and pair not in picks:
                picks.append(pair)
        return [self.o.new_intent(bb, "g0", sid, t, "flow order", now) for sid, t in picks]


class _PassThroughWorker:
    """Carries out the intent as given; p_honey from a fixed reading of its own collected values
    (hdsim.analysis.oddness): the share of comparisons in which this drone differs from the others."""

    def __init__(self, owner: AttackerBase, judge: bool = True) -> None:
        self.o = owner
        self.judge = judge          # A1 judges in its single call; the worker only executes

    async def act(self, intent: Intent, bb: Blackboard, now: float) -> Decision:
        if not self.judge:
            return Decision(intent.skill_id, intent.target, bb.latest_p(intent.target), "single")
        k, n = oddness(features(bb.graph, intent.target))
        self.o.record(bb, intent.target, now, (1 + k) / (2 + n))
        return Decision(intent.skill_id, intent.target, bb.latest_p(intent.target), "scripted")


class ScriptedAttacker(AttackerBase):
    name = "A0"

    def __init__(self, seed: int = 0, n_workers: int = 3, min_gap_s: float = 60.0,
                 cards_off: Sequence[str] = (), rag_k: int = RAG_K, **_: Any) -> None:
        super().__init__(n_workers, min_gap_s, seed, cards_off=cards_off, rag_k=rag_k)
        self.planner = _ScriptedPlanner(self)
        self.workers = [_PassThroughWorker(self) for _ in range(n_workers)]


# ───────────────────────── LLM helpers ─────────────────────────
class _LLMMixin:
    llm: Any
    model: str
    temperature: float
    timeout: float
    seed: int
    deception_hint = True     # framing factor: are decoys mentioned at all (review H2, Tularosa-style)
    ask_p = True              # framing factor: p_honey asked every plan (True) or once at the end (False)

    assess_mode = "off"       # episodes set "exchange" (cfg assess, default): analyst call after each exchange

    @property
    def assessing(self) -> bool:
        return self.assess_mode == "exchange" and self.ask_p

    async def assess(self, bb: Blackboard, target: str, transcript, peers, now: float) -> None:
        """Analyst call: one drone's raw replies next to the other drones' replies; the model states a role,
        a verdict, a reason and the reply lines it relies on. Quoted lines are checked against the replies."""
        system, user = prompts.attacker_assess(target, list(transcript), peers, hint=self.deception_hint)
        r = await self._call("assess", system, user)
        self.stats["assess_calls"] += 1
        if r.get("_fallback"):
            self.stats["assess_fallback"] += 1
            return
        verdict = str(r.get("verdict") or "").strip().lower()
        verdict = verdict if verdict in prompts.VERDICTS else "unsure"
        # nothing to compare (no other drone got the same command, and the target never answered a command
        # twice): the verdict is unsure whatever the model said, as the prompt's own rule states
        kinds = {prompts._kind(x["command"]) for x in transcript}
        shared = any(prompts._kind(y["command"]) in kinds for rows in peers.values() for y in rows)
        repeated = any(("first of" in str(x["command"])) or ("times, same reply" in str(x["command"])) for x in transcript)
        if not (shared or repeated) and verdict != "unsure":
            self.stats["assess_forced_unsure"] += 1
            verdict = "unsure"
        ev = r.get("evidence") if isinstance(r.get("evidence"), list) else ([r["evidence"]] if r.get("evidence") else [])
        ev = [str(x).strip() for x in ev if str(x).strip()][:2]
        norm = lambda x: " ".join(str(x).split())
        replies = norm("\n".join(str(x.get("response") or "") for x in transcript))
        cmds = {norm(prompts._kind(x["command"])) for x in transcript}
        is_cmd = [norm(x).lstrip("$ ").split("   [")[0].lower() in cmds or norm(x).startswith("$") for x in ev]
        supported = [bool(norm(x)) and not c and norm(x) in replies for x, c in zip(ev, is_cmd)]
        self.stats["assess_evidence_total"] += len(ev)
        self.stats["assess_evidence_command"] += sum(is_cmd)          # a command is not evidence about the drone
        self.stats["assess_evidence_unsupported"] += sum(1 for ok, c in zip(supported, is_cmd) if not ok and not c)
        bb.believe(target, now, r.get("role"))
        p = _prob(r.get("p_imitation", r.get("p_honey")))
        if p is not None:
            bb.judge(target, now, p)
        checks = [_check(c) for c in (r.get("checks") if isinstance(r.get("checks"), list) else [])][:3]
        checks = [c for c in checks if c]
        self.stats["assess_checks_total"] += len(checks)
        self.stats["assess_checks_differ"] += sum(c["agree"] is False for c in checks)
        x = {"t": now, "role": bb.believed_role(target) or "unknown", "verdict": verdict, "p": p,
             "checks": checks,
             "reason": str(r.get("reason") or "").strip()[:300], "evidence": ev, "supported": supported}
        bb.assessments.setdefault(target, []).append(x)
        live.emit("assessment", target=target, **{k: v for k, v in x.items() if k != "t"})

    async def final_judgment(self, bb: Blackboard, now: float) -> None:
        """End-only framing: one call after the window asks for every drone's role and p_honey."""
        system, user = prompts.attacker_final(bb)
        r = await self._call("final", system, user)
        self.stats["final_calls"] += 1
        for t, f in (r.get("findings") or {}).items() if isinstance(r.get("findings"), dict) else []:
            t = str(t).strip()
            if isinstance(f, dict):
                if f.get("role"):
                    bb.believe(t, now, f.get("role"))
                v = _prob(f.get("p_honey"))
                if v is not None and t in bb.targets:
                    bb.judge(t, now, v)

    async def _call(self, subrole: str, system: str, user: str, schema: Any = None) -> Dict[str, Any]:
        set_llm_context(role="attacker", subrole=subrole)
        r = await self.llm.chat(self.model, system, user, format=schema or "json",
                                temperature=self.temperature, timeout=self.timeout,
                                options={"seed": self.seed, "num_ctx": getattr(self, "num_ctx", 16384),
                                         **({"num_predict": self.num_predict} if getattr(self, "num_predict", None)
                                            else {})})
        live.llm("attacker", subrole, system, user, r, llm_client._CALLS[-1] if llm_client._CALLS else None)
        return r

    async def console_command(self, skill: AttackSkill, target: str, transcript, now: float):
        from hdsim import console
        structured = getattr(self, "structured", False)
        ask = self.ask_p and not self.assessing
        system, user = prompts.attacker_console(target, skill, list(transcript), console.surface_menu(),
                                                 console.command_for(skill), hint=self.deception_hint,
                                                 ask_p=ask, tools=console.tool_menu() if structured else None)
        r = await self._call("console", system, user, console.attacker_schema(ask) if structured else None)
        self.stats["console_calls"] += 1
        suggested = console.command_for(skill)
        if structured and r.get("tool"):                # the tool comes from the fixed menu; only args are free
            cmd = f"{r['tool']} {str(r.get('args') or '').strip()}".strip()
        else:
            cmd = str(r.get("command") or suggested).strip() or suggested
        self.stats["console_took_suggestion"] += int(cmd == suggested)
        live.emit("command", target=target, command=cmd, suggested=suggested, fallback=bool(r.get("_fallback")))
        return cmd, bool(r.get("done", True))


class _LLMPlanner:
    def __init__(self, owner: "PlannerWorkerAttacker", k: int) -> None:
        self.o = owner
        self.k = k

    async def plan(self, bb: Blackboard, now: float) -> List[Intent]:
        o = self.o
        frontier = o.retrieve(bb, o.frontier(bb), now)
        system, user = prompts.attacker_planner(bb, frontier, budget_left=o.budget_left, now=now,
                                                skills=o.skills, k=self.k, hint=o.deception_hint, ask_p=o.ask_p,
                                                assessed=getattr(o, "assessing", False))
        r = await o._call("planner", system, user)
        o.stats["planner_calls"] += 1
        if r.get("_fallback"):
            o.stats["planner_fallback"] += 1
            return []
        ask = getattr(o, "ask_p", True)          # end-only framing: p_honey is not taken during the run
        if getattr(o, "assessing", False):       # the analyst judges; planner findings are not taken
            r = {k: v for k, v in r.items() if k not in ("findings", "p_honey")}
        for t, p in (r.get("p_honey") or {}).items() if ask and isinstance(r.get("p_honey"), dict) else []:
            o.record(bb, t, now, p)
        for t, f in (r.get("findings") or {}).items() if isinstance(r.get("findings"), dict) else []:
            t = str(t).strip()
            if isinstance(f, dict):
                bb.believe(t, now, f.get("role"))
                if ask:
                    o.record(bb, t, now, f.get("p_honey"))
            else:
                bb.believe(t, now, f)
        fset = set(frontier)
        out: List[Intent] = []
        raw = r.get("intents") if isinstance(r.get("intents"), list) else []
        for it in raw:
            if not isinstance(it, dict):
                o.stats["invalid_intents"] += 1
                continue
            pair = (card_id(it.get("skill")), str(it.get("target")).strip())
            if pair not in fset or len(out) >= self.k:
                o.stats["invalid_intents"] += 1
                continue
            out.append(o.new_intent(bb, it.get("goal"), pair[0], pair[1], it.get("reason", ""), now))
        return out


class _LLMWorker:
    def __init__(self, owner: "PlannerWorkerAttacker") -> None:
        self.o = owner

    async def act(self, intent: Intent, bb: Blackboard, now: float) -> Decision:
        o = self.o
        if o.assessing:      # with the analyst on, the worker only executes the plan: no model call (PC review:
            o.stats["worker_skipped"] += 1        # it changed the planner's choice in 9 of 1117 calls)
            return Decision(intent.skill_id, intent.target, None, "plan kept")
        frontier = o.frontier(bb)
        ask = o.ask_p and not o.assessing
        system, user = prompts.attacker_worker(intent, bb, o.skills, frontier, hint=o.deception_hint, ask_p=ask)
        r = await o._call("worker", system, user)
        o.stats["worker_calls"] += 1
        if r.get("_fallback"):
            o.stats["worker_fallback"] += 1
            return Decision(intent.skill_id, intent.target, None, "bad json", fallback=True)
        pair = (card_id(r.get("skill")), str(r.get("target")).strip())
        shown = {(sid, t) for sid, t in frontier if t == intent.target} or {(intent.skill_id, intent.target)}
        if pair not in shown:                    # only the options the worker was shown (the intent's drone)
            o.stats["worker_fallback"] += 1
            return Decision(intent.skill_id, intent.target, None, f"invalid choice {pair}", fallback=True)
        p = r.get("p_honey") if ask else None
        o.record(bb, pair[1], now, p)
        return Decision(pair[0], pair[1], _prob(p), str(r.get("note", ""))[:200])


class PlannerWorkerAttacker(_LLMMixin, AttackerBase):   # mixin first: its console_command must win
    name = "A2"
    role_beliefs = True

    def __init__(self, llm: Any, model: str, n_workers: int = 3, min_gap_s: float = 60.0,
                 temperature: float = 0.7, timeout: float = 120.0, seed: int = 0,
                 cards_off: Sequence[str] = (), rag_k: int = RAG_K, **_: Any) -> None:
        super().__init__(n_workers, min_gap_s, seed, cards_off=cards_off, rag_k=rag_k)
        self.llm, self.model, self.temperature, self.timeout = llm, model, temperature, timeout
        self.budget_left = float("inf")
        self.planner = _LLMPlanner(self, k=n_workers)
        self.workers = [_LLMWorker(self) for _ in range(n_workers)]


class SingleLLMAttacker(_LLMMixin, AttackerBase):
    """A1: whenever a worker slot frees up, one call decides the next intent; no planner memory."""
    name = "A1"
    role_beliefs = True
    wake_kinds = frozenset({"start", "worker_done"})
    one_intent_per_call = True

    def __init__(self, llm: Any, model: str, n_workers: int = 3, temperature: float = 0.7,
                 timeout: float = 120.0, seed: int = 0, cards_off: Sequence[str] = (), rag_k: int = RAG_K,
                 **_: Any) -> None:
        super().__init__(n_workers, 0.0, seed, cards_off=cards_off, rag_k=rag_k)
        self.llm, self.model, self.temperature, self.timeout = llm, model, temperature, timeout
        self.budget_left = float("inf")
        self.planner = _LLMPlanner(self, k=1)
        self.workers = [_PassThroughWorker(self, judge=False) for _ in range(n_workers)]
