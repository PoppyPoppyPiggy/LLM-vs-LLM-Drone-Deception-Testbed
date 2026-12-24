"""Event-driven episode loop.

No turns: attack workers start abstract skills that take sampled simulated time; completions are
events. The attacker planner wakes only on events (new fact, worker done, large p_honey shift) with
its own minimum gap. The episode ends at the mission window or when the cost budget cannot pay for
the next skill; skills still running then are logged as cancelled.

Ground truth (theta, profiles) is read here only to drive the world and is written only into the
"eval" part of the result, never into anything an agent sees.
"""
from __future__ import annotations

import random
import re
import itertools
from dataclasses import asdict
from typing import Any, Dict, List, Optional

from core import llm_client
from hdsim import live, timing
from hdsim.agents.base import Blackboard, Decision
from hdsim.analysis import features, oddness
from hdsim.graph import ExplorationGraph, Fact, Intent
from hdsim.invariants import InvariantState
from hdsim.kernel import Kernel, late_summary
from hdsim.observe import CRED_KINDS, Defense, Observation, _Emitter, _center, _slot_pos, execute
from hdsim.skills.catalog import load_attack_skills, load_deception_skills
from hdsim.skills.facts import GLOBAL_KINDS, TRANSFERABLE_KINDS
from hdsim.world import World, build_world
import hdsim.console as _console_hd

REPEAT_MAX = 3      # the same command to the same drone, same reply each time: not sent a fourth time
COMPROMISE_KINDS = frozenset({"c2_control", "companion_shell", "persistence"})
PRESENCE_KINDS = frozenset({"rf_presence", "drone_located"})   # true of any drone: not deceptive content
IO_ALIASES = {"protocol": "wire", "abstract": "card"}

DEFAULTS = {"window_s": 1200.0, "budget": 200.0, "n_nodes": 5, "honey_ratio": 0.4, "mode": "event",
            "legacy_steps": 12}

# legacy bridge: the manuscript's 7 attacker actions mapped onto cards (None = disengage)
LEGACY_ACTIONS: Dict[str, Optional[str]] = {
    "mavlink_passive_listen": "R5",
    "mavlink_command_inject": "I8",
    "signature_check": "R6",
    "companion_lateral": "R8",
    "companion_credential_replay": "I7",
    "companion_http_probe": "R3",
    "disengage": None,
}
_LEGACY_OF = {v: k for k, v in LEGACY_ACTIONS.items() if v}
_LEGACY_SEED = ("rf_presence", "wifi_access", "telemetry_stream", "mavlink_endpoint", "companion_found")


def _conditions(cfg: Dict[str, Any]) -> Dict[str, str]:
    """Plain names of the attacker and defender, for people watching (hdsim/labels.py)."""
    from hdsim.labels import ATTACKERS, DEFENDERS
    out = {}
    if cfg.get("attacker") in ATTACKERS:
        out["attacker"] = ATTACKERS[cfg["attacker"]][1]
    if cfg.get("defender") in DEFENDERS:
        out["defender"] = DEFENDERS[cfg["defender"]][1]
    if cfg.get("attacker_model"):
        out["model"] = str(cfg["attacker_model"])
    return out


SNIFF_WINDOW_S = 10.0     # twin cells: a sniff shows the last 10 s of frames the attacker overheard


class _Episode:
    def __init__(self, cfg: Dict[str, Any], seed: int, attacker: Any, defender: Any,
                 sink: Optional[live.Sink] = None) -> None:
        self.cfg = {**DEFAULTS, **cfg}
        # paper names: "protocol" = protocol-level (medium-interaction) exchange, "abstract" = action-level
        self.cfg["io"] = IO_ALIASES.get(self.cfg.get("io"), self.cfg.get("io"))
        self.seed = seed
        self.skills = load_attack_skills()
        ratio = defender.honey_ratio if getattr(defender, "honey_ratio", None) is not None \
            else self.cfg["honey_ratio"]
        roles = self.cfg.get("honey_roles") or ("follower",)
        roles = tuple(r.strip() for r in roles.split(",")) if isinstance(roles, str) else tuple(roles)
        self.world: World = build_world(int(self.cfg["n_nodes"]), float(ratio), seed, self.skills, honey_roles=roles)
        # clock: sim (discrete events) | realtime (twin cells: events at wall time, handlers concurrent; spec 5)
        clock = self.cfg.get("clock") or ("realtime" if self.cfg.get("twin") == "inet" else "sim")
        if clock not in ("sim", "realtime"):
            raise ValueError(f"clock {clock!r}")
        if self.cfg.get("twin") == "inet" and clock != "realtime":
            raise ValueError("twin: inet runs against live firmware and a real-time network; it needs clock: realtime")
        self.k = Kernel(seed, realtime=clock == "realtime", scale=float(self.cfg.get("clock_scale", 1.0)))
        self.atk, self.dfn = attacker, defender
        self.bb = Blackboard(graph=ExplorationGraph(), targets=[v["id"] for v in self.world.public_view()])
        self.inv = {n.id: InvariantState() for n in self.world.all_nodes()}
        self.exposed: Dict[str, Dict[str, Any]] = {}     # decoy asset opaque -> how it was exposed
        self.breadcrumb_facts: List[int] = []           # event ids of facts that point into the decoy network
        self._wire_hist: Dict[str, List[Dict[str, Any]]] = {}   # per-drone console transcript (wire mode)
        self.eids = itertools.count(1)
        self.trace: List[Dict[str, Any]] = []
        self.queue: List[Intent] = []
        self.idle = list(range(len(attacker.workers)))
        self.inflight: Dict[int, Any] = {}           # worker -> kernel event
        self.spent = 0.0
        self.end_reason: Optional[str] = None
        # swarm twin (spec 2026-12-17): off = emulator link model; fake = in-process model; inet = OMNeT++/INET
        self.twin: Any = None
        self.twin_state: Dict[str, Any] = {"mode": self.cfg.get("twin", "off"), "valid": True, "reason": "",
                                           "exchanges": 0, "lost": 0}
        self.retry_scheduled: Optional[float] = None
        self.first_real: Optional[float] = None
        self.first_honey: Optional[float] = None
        self.honey_facts: List[int] = []
        self.compromised: Dict[str, float] = {}          # opaque -> first compromise time (eval only)
        self.tokens_used: List[str] = []
        self.rates = timing.rates(self.cfg.get("reasoning_time"))
        self.planning_until = 0.0
        self.think = {"attacker": 0.0, "defender": 0.0, "defense_exposed": 0.0, "analyst": 0.0}
        self._kept: Dict[str, Any] = {}           # per honeydrone: last persona card and the groups it keeps
        self.plans: List[Dict[str, Any]] = []
        self.fact_t: Dict[int, float] = {}
        self.sink = sink
        if sink is not None:
            sink.clock = lambda: self.k.now
        if hasattr(attacker, "deception_hint"):     # framing factors (review H2)
            attacker.deception_hint = bool(self.cfg.get("deception_hint", True))
            attacker.ask_p = str(self.cfg.get("ask_p_honey", "every_plan")) != "end_only"
            attacker.assess_mode = str(self.cfg.get("assess", "exchange"))   # analyst call per exchange, or "off"
        for agent in (attacker, defender):         # long per-drone memory: never let Ollama cut the prompt
            agent.num_ctx = int(self.cfg.get("num_ctx", 16384))
            # cap on generated tokens: a runaway generation ends here and falls back, instead of at the timeout
            agent.num_predict = int(self.cfg["num_predict"]) if self.cfg.get("num_predict") else None
        defender.rates = self.rates                # a written reply's wait comes from its tokens
        import hdsim.console as _console
        _console.LINK_AUTH = str(self.cfg.get("link_auth", "open"))   # set every episode: no carry-over
        _console.SIGNED_FROM = None                                      # harden_on_contact sets it in-episode
        self.hardening: Dict[str, Any] = {}
        if hasattr(defender, "console_prompt"):
            defender.console_prompt = str(self.cfg.get("defender_prompt", "state"))
            # deception technique factors (docs/superpowers/specs/2026-12-16-deception-techniques-design.md)
            defender.persona_memory = bool(self.cfg.get("persona_memory", False))
            defender.repair = int(self.cfg.get("repair", 0))
            defender.reply_cache = bool(self.cfg.get("reply_cache", False))
            defender.body_replies = bool(self.cfg.get("body_replies", False))
            defender.fallback = str(self.cfg.get("fallback", "persona"))
        if hasattr(defender, "team_ledger"):       # the defence team's workers (2026-12-17 design)
            defender.team_ledger = bool(self.cfg.get("team_ledger", True))
            defender.team_lures = bool(self.cfg.get("team_lures", False))
            defender.team_escalation = bool(self.cfg.get("team_escalation", False))
        for agent in (attacker, defender):         # schema-constrained output for both sides (a common condition)
            agent.structured = bool(self.cfg.get("structured_output", False))
        if hasattr(defender, "attach"):
            reals = [n for n in self.world.nodes if n.theta == "real"]
            defender.attach([n for n in self.world.nodes if n.theta == "honey"], self.world.swarm.public(),
                            used_slots=[n.slot for n in reals],
                            n_slots=sum(n.theta != "gcs" for n in self.world.nodes))

    # ── attacker side ──
    def _retry_at(self, t: float, kind: str) -> None:
        if self.retry_scheduled != t:
            self.retry_scheduled = t
            self.k.schedule(t - self.k.now, "planner_retry", wake_kind=kind)

    async def wake(self, kind: str) -> None:
        now = self.k.now
        if now < self.planning_until:          # the planner is still reasoning: the event waits for it
            self.atk.pending = True
            self._retry_at(self.planning_until, kind)
            return
        if self.atk.on_event(kind, self.bb, now):
            self.atk.mark_woken(now)
            if hasattr(self.atk, "budget_left"):
                self.atk.budget_left = self.cfg["budget"] - self.spent
            calls = 1
            if getattr(self.atk, "one_intent_per_call", False):     # A1: one call per free worker
                calls = max(1, len(self.idle) - len(self.queue))
            n0 = len(llm_client._CALLS)
            intents: List[Intent] = []
            for _ in range(calls):
                intents.extend(await self.atk.planner.plan(self.bb, now))
            think = timing.think_s(timing.own(llm_client._CALLS[n0:]), self.rates)
            self.think["attacker"] += think
            ret = getattr(self.atk, "retrievals", [])
            plan = {"t": round(now, 3), "think_s": think, "n_intents": len(intents), "wake": kind}
            self.plans.append(plan)
            live.emit("plan", **plan, intents=[[i.id, i.goal_id, i.skill_id, i.target, i.reason, list(i.basis)]
                                               for i in intents],
                      retrieval=ret[-1] if ret and ret[-1]["t"] == round(now, 3) else None)
            if think > 0:
                self.planning_until = now + think
                self.k.schedule(think, "plan_ready", intents=intents)
            else:
                self.queue.extend(intents)
            if self.atk.take_shift():
                pass                                  # judgments from the planner itself never re-wake it
        nxt = self.atk.next_wake_time()
        if nxt is None and not self.queue and not self.inflight and self.atk.last_wake is not None:
            nxt = self.atk.last_wake + max(self.atk.min_gap_s, 1.0)    # nothing planned, nothing running: retry
            kind = "worker_done" if "worker_done" in self.atk.wake_kinds else kind
        if nxt is not None:
            if kind not in self.atk.wake_kinds:   # a retry must wake the planner, or it loops at a past time
                kind = "worker_done" if "worker_done" in self.atk.wake_kinds else sorted(self.atk.wake_kinds)[0]
            self._retry_at(max(nxt, now), kind)

    async def dispatch(self) -> None:
        while self.idle and self.queue and self.end_reason is None:
            w = self.idle.pop(0)
            intent = self.queue.pop(0)
            n0 = len(llm_client._CALLS)
            d: Decision = await self.atk.workers[w].act(intent, self.bb, self.k.now)
            think = timing.think_s(timing.own(llm_client._CALLS[n0:]), self.rates)
            self.think["attacker"] += think
            skill = self.skills.get(d.skill_id) or self.skills[intent.skill_id]
            if d.fallback:
                self._start(w, intent, d, skill, skill.duration_s[0] + think, 0.0, think)
                continue
            if self.spent + skill.cost > self.cfg["budget"]:
                self.idle.insert(0, w)
                self._end("budget")
                return
            self.spent += skill.cost
            self._start(w, intent, d, skill, self.k.rng.uniform(*skill.duration_s) + think, skill.cost, think)
        if self.atk.take_shift():
            await self.wake("p_shift")

    def _start(self, w: int, intent: Intent, d: Decision, skill, dur: float, cost: float,
               think: float = 0.0) -> None:
        self.inflight[w] = self.k.schedule(dur, "skill_done", worker=w, intent=intent, decision=d,
                                           skill=skill.id, cost=cost, t_start=self.k.now, think=think)
        live.emit("start", worker=w, intent=intent.id, goal=intent.goal_id, skill=skill.id, target=d.target,
                  dur_s=round(dur, 3), think_s=think, cost=cost, fallback=d.fallback, note=d.note, p_honey=d.p_honey)

    def _end(self, reason: str) -> None:
        if self.end_reason is None:
            self.end_reason = reason

    def _token_for(self, skill, target: str) -> Optional[str]:
        kinds = [k for k in skill.requires if k in CRED_KINDS]
        if not kinds:
            return None
        own = [f.value for f in self.bb.graph.facts if f.kind in kinds and f.target == target]
        any_ = [f.value for f in self.bb.graph.facts if f.kind in kinds]
        return (own or any_ or [None])[-1]

    # ── world side ──
    async def resolve(self, skill_id: str, target: str, legacy: bool = False) -> Dict[str, Any]:
        skill = self.skills[skill_id]
        node = self.world.by_opaque(target)
        now = self.k.now
        defense, dlog = None, None
        latency = 0.0
        if node.theta == "honey":
            n0, r0 = len(llm_client._CALLS), len(getattr(self.dfn, "retrievals", []))
            mode = self.cfg.get("sticky_groups", "freeze")
            mode = "grow" if mode is True else (mode or "off")
            last_sid, kept = self._kept.get(node.id, (None, None))
            if mode == "freeze" and kept is not None:
                # freeze (default): the configuration set at first contact holds for the engagement; the
                # defender is not asked again, so neither its card nor its time changes the reply
                sid, keep = last_sid, set(kept)
            else:
                sid, keep = await self.dfn.respond(node, skill, now, inv=self.inv[node.id])
                if mode == "grow" and kept is not None:  # kept groups only accumulate
                    keep = set(keep) | kept
                if mode in ("freeze", "grow"):          # a probe the defender left unanswered keeps the persona
                    sid = sid or last_sid
                    if sid:
                        self._kept[node.id] = (sid, frozenset(keep))
            dthink = timing.think_s(timing.own(llm_client._CALLS[n0:]), self.rates)
            # a kept timing group answers from a pre-composed script, so the model's time is not exposed
            latency = 0.0 if "timing" in keep else dthink
            self.think["defender"] += dthink
            self.think["defense_exposed"] += latency
            defense = Defense(sid, frozenset(keep), self.dfn.pool_for(node), self.dfn.story_for(node),
                              self.dfn.lure_for(node), latency_ms=latency * 1000.0)
            rets = getattr(self.dfn, "retrievals", [])[r0:]
            dlog = {"skill": sid, "maintained": sorted(keep), "lure": defense.lure, "think_s": dthink,
                    "latency_s": latency, "retrieved": rets[-1]["hits"] if rets else None}
            live.emit("defense", node=target, attack=skill_id, **dlog)
        token = None if skill.local else self._token_for(skill, target)
        if token:
            self.tokens_used.append(token)
        command = response = None
        hist: List[Dict[str, Any]] = []
        operator = 0.0
        if self.cfg.get("io") == "wire" and not skill.local:
            self._op_s = 0.0
            obs, wlat, command, response, hist = await self._wire_exchange(skill, node, defense, now)
            latency += wlat
            operator = self._op_s
        else:
            obs = execute(skill, node, self.world, self.bb.graph, defense, self.k.rng,
                          token=token, inv=self.inv[node.id], now=now)
        new_facts = []
        for kind, tgt, value in obs.facts:
            f = Fact(kind, tgt, value, next(self.eids))
            new_facts.append(f)
            if node.theta == "honey" and kind not in PRESENCE_KINDS and not skill.local:
                self.honey_facts.append(f.event_id)
            if node.theta == "honey" and kind in CRED_KINDS:
                self.dfn.on_credential(node, value)
        return {"obs": obs, "facts": new_facts, "defense": dlog, "latency_s": latency, "operator_s": operator,
                "command": command, "response": response, "exchanges": hist}

    def _spent_out(self, target: str, cmd_text: str) -> bool:
        e = self.bb.memory.get(target, {}).get(str(cmd_text).strip()) or self.bb.memory.get(target, {}).get(str(cmd_text))
        return bool(e) and e["n"] >= REPEAT_MAX and e["first"][1] == e.get("last", e["first"])[1]

    async def _wire_exchange(self, skill, node, defense, now):
        """Wire mode: the attacker issues protocol commands and reads raw responses; a honeydrone's
        responses are written by the defender (LLM) and validated, a genuine drone's by the emulator.
        Facts come only from claims the response text supports (console.wire_facts)."""
        from hdsim.console import marks_injection, marks_session, parse_command, render_response, wire_facts
        if not all(self.bb.graph.known(k, node.opaque) for k in skill.requires if k not in CRED_KINDS):
            return Observation(False, [], "no prerequisite met"), 0.0, None, None, []
        hist = self._wire_hist.setdefault(node.opaque, [])
        start = len(hist)                          # this exchange's commands only, for the trace row
        facts: List[Tuple[str, Optional[str], str]] = []
        wire = command = response = None
        total_lat = 0.0
        for _ in range(int(self.cfg.get("max_commands", 3))):
            n0 = len(llm_client._CALLS)
            cmd_text, done = await self.atk.console_command(skill, node.opaque, self.bb.exchanges(node.opaque), now)
            if self._spent_out(node.opaque, cmd_text):    # sent REPEAT_MAX times, same reply: ask once for another
                note = {"command": "(note)", "response": f"`{cmd_text.strip()}` was sent {REPEAT_MAX} times to this "
                        "drone with the same reply and will not be sent again. Write a different command."}
                cmd_text, done = await self.atk.console_command(
                    skill, node.opaque, self.bb.exchanges(node.opaque) + [note], now)
            op = timing.think_s(timing.own(llm_client._CALLS[n0:]), self.rates)   # the attacker waits for its own operator
            self.think["attacker"] += op
            self._op_s = getattr(self, "_op_s", 0.0) + op
            if self._spent_out(node.opaque, cmd_text):
                self.__dict__.setdefault("repeat_blocked", 0)
                self.repeat_blocked += 1
                break
            c = parse_command(cmd_text)
            # honeydrones draw from their own stream, so a cell's defender cannot shift the genuine drones'
            # noise and acceptance draws: same seed, same genuine side in every cell (review M8)
            rng = (self.__dict__.setdefault("_hrng", {}).setdefault(node.id, random.Random(f"honey:{self.seed}:{node.id}"))
                   if node.theta == "honey" else self.k.rng)
            em = _Emitter(node, self.world, defense, self.inv[node.id], rng, now)
            if (node.theta == "honey" and self.cfg.get("harden_on_contact") and _console_hd.SIGNED_FROM is None
                    and _console_hd.is_contact(c)):
                # cell e4: the defence's first sight of an intruder (a command on a honeydrone) signs the swarm's
                # control links from now on; honeydrones take the backup station's key their lures carry
                _console_hd.SIGNED_FROM = now
                self.hardening = {"t": round(now, 3), "by": node.opaque, "command": cmd_text}
                live.emit("harden", node=node.opaque, t=round(now, 3))

            live_twin = hasattr(self.twin, "genuine")
            if live_twin and node.theta == "honey":       # the honeydrone's own body: live values and reference
                # one moment for both: the reference the reply is checked against shows the same body values the
                # model was given (heading, mode and status are checked exactly; a later clock moved them on)
                t_body = self.twin.clock()
                em.body = self.twin.body(node.opaque, t_body)
                em.ref_fn = (lambda cc, _n=node, _em=em, _t=t_body: self.twin.reference(
                    _n.opaque, cc, _t, {**_em.identity(), "mission": _em.mission()["mission"]},
                    fallback=lambda: render_response(cc, _n, _em, self.world, rng)))

            async def answer():
                if live_twin and c.ok and c.surface == "radio" and c.verb in ("scan", "sniff"):
                    return await self._radio_answer(node, c), 0.0    # the air itself, for every target
                if c.ok and c.surface == "radio" and c.verb in ("scan", "sniff"):
                    # what the attacker's radio receives is physics, not a honeydrone model's text: the emulator's
                    # radio model answers for every target, as the twin's air does (matched cells split alike)
                    return render_response(c, node, em, self.world, rng), 0.0
                if node.theta == "honey" and defense is not None and defense.skill_id is not None:
                    return await self.dfn.write_response(node, c, defense, em, self.world, rng)
                if live_twin and node.theta != "honey":
                    return self._genuine_answer(node, c, em, rng), 0.0
                return render_response(c, node, em, self.world, rng), 0.0
            twin_rec = None
            if self.twin is not None:          # the probe and the reply cross the twin; a model's time comes on top
                text, link_s, twin_rec, lat = await self._twin_carry(node, c, answer)
                if text is None:
                    break
                lat += link_s
            else:
                text, lat = await answer()
                if self.cfg.get("link_delay", True):   # every reply crosses the link; a model's time comes on top
                    lat += em.link_delay_s()
            total_lat += lat
            if node.theta == "honey" and getattr(self.dfn, "team_lures", False):
                self._expose_named(text, node.opaque)   # a honeydrone reply that names the backup ground station
            if marks_injection(c, text):          # an accepted command changes what this drone reports next
                self.inv[node.id].injected = True
            if marks_session(c, text):            # a granted companion login: this drone's shell answers from now on
                self.inv[node.id].session = True
            command, response = c.raw, text
            hist.append({"command": c.raw, "response": text, "t": round(em.t, 3), **({"twin": twin_rec} if twin_rec else {})})
            self.bb.remember(node.opaque, c.raw, text, now)
            line = text.splitlines()[0] if text else "(no response)"
            wire = f"$ {c.raw} -> {line}"
            got = [(k, node.opaque if t == "TARGET" else t, line) for k, t, v in wire_facts(c, text, skill.yields)]
            have = {k for k, _, _ in facts}
            facts.extend((k, t, v) for k, t, v in got if k not in have)
            if done or got:
                break
        return Observation(bool(facts), facts, wire or "(no command)"), total_lat, command, response, hist[start:]

    async def _assess(self, target: str) -> None:
        """The attacker's analyst reads this drone's raw exchanges next to the other drones' latest ones and
        states role, verdict and reason. Its model time runs beside the workers (an analyst seat), counted
        under think['analyst']."""
        if not getattr(self.atk, "assessing", False):
            return
        mine = self.bb.exchanges(target)
        peers = {t: self.bb.exchanges(t) for t in self.bb.targets if t != target and self.bb.memory.get(t)}
        if not mine:
            return
        n0 = len(llm_client._CALLS)
        await self.atk.assess(self.bb, target, mine, peers, self.k.now)
        self.think["analyst"] += timing.think_s(timing.own(llm_client._CALLS[n0:]), self.rates)

    def _book(self, target: str, obs: Observation, facts: List[Fact]) -> None:
        now = self.k.now
        for f in facts:
            self.fact_t[f.event_id] = round(now, 3)
        if obs.success and COMPROMISE_KINDS.intersection(k for k, _, _ in obs.facts):
            theta = self.world.by_opaque(target).theta
            self.compromised.setdefault(target, now)
            if theta == "real" and self.first_real is None:
                self.first_real = now
            if theta == "honey" and self.first_honey is None:
                self.first_honey = now

    def _expose(self, by: str, skill_id: str, facts: List[Fact]) -> None:
        """A hidden decoy asset becomes a target once a fact names it (by target or in its value).
        Event mode only: the legacy bridge visits a fixed list of drones."""
        ids = {a.id for a in self.world.assets}
        names = {a.opaque for a in self.world.assets}
        for f in facts:
            if f.target in names or self.world.ledger.origin(str(f.value)) in ids:
                self.breadcrumb_facts.append(f.event_id)
        for a in self.world.assets:
            if a.opaque in self.exposed:
                continue
            if any(f.target == a.opaque or f'"{a.opaque}"' in str(f.value) for f in facts):
                self.exposed[a.opaque] = {"t": round(self.k.now, 3), "by": by, "skill": skill_id}
                if a.opaque not in self.bb.targets:
                    self.bb.targets.append(a.opaque)
                live.emit("expose", node=a.opaque, by=by, skill=skill_id)

    def _expose_named(self, text: str, by: str) -> None:
        """A hidden asset that a reply names (as a whole word) becomes one of the attacker's targets: the
        attacker read it on the wire. Used for the defence team's lures, which name the backup ground
        station or carry its key."""
        import re
        for a in self.world.assets:
            if a.opaque in self.exposed:
                continue
            key = getattr(getattr(self.dfn, "book", None), "decoy_key", "")
            if re.search(rf"\b{re.escape(a.opaque)}\b", text or "") or (key and key in (text or "")):
                self.exposed[a.opaque] = {"t": round(self.k.now, 3), "by": by, "skill": "team_lure"}
                if a.opaque not in self.bb.targets:
                    self.bb.targets.append(a.opaque)
                live.emit("expose", node=a.opaque, by=by, skill="team_lure")

    def _goals(self) -> None:
        if hasattr(self.atk, "update_goals"):
            for c in self.atk.update_goals(self.bb, self.k.now):
                live.emit("goal", **{("goal_kind" if k == "kind" else k): v for k, v in c.items() if k != "t"})

    async def on_done(self, ev) -> None:
        p = ev.payload
        w, intent, d = p["worker"], p["intent"], p["decision"]
        if not d.fallback and "res" not in p:
            res = await self.resolve(p["skill"], d.target)
            wait = res["latency_s"] + res.get("operator_s", 0.0)
            if wait > 0:                         # the attacker waits for the replies and for its own operator
                self.inflight[w] = self.k.schedule(wait, "skill_done", **{**p, "res": res})
                return
            p = {**p, "res": res}
        self.inflight.pop(w, None)
        if intent in self.bb.plan:
            self.bb.plan.remove(intent)
        row = {"t": round(self.k.now, 3), "t_start": round(p["t_start"], 3), "worker": w,
               "intent_id": intent.id, "skill": p["skill"], "target": d.target, "cost": p["cost"],
               "p_honey": d.p_honey, "fallback": d.fallback, "cancelled": False,
               "think_s": p.get("think", 0.0), "defense_latency_s": 0.0}
        new = False
        if d.fallback:
            row.update(success=False, facts=[], wire="(no decision)", defense=None)
        else:
            res = p["res"]
            obs = res["obs"]
            for f in res["facts"]:
                new |= self.bb.graph.add_fact(f, intent.id)
            self._book(d.target, obs, res["facts"])
            self._expose(d.target, p["skill"], res["facts"])
            row["defense_latency_s"] = res["latency_s"]
            self.bb.observations.append({"t": self.k.now, "target": d.target, "skill": p["skill"],
                                         "wire": obs.wire})
            if self.cfg.get("io") != "wire":         # action level: the action and its result are the exchange
                self.bb.remember(d.target, p["skill"], obs.wire, self.k.now)
            if not obs.success:
                self.bb.failures.append({"skill": p["skill"], "target": d.target})
            await self._assess(d.target)
            row.update(success=obs.success, facts=[[f.kind, f.target, f.value, f.event_id] for f in res["facts"]],
                       wire=obs.wire, defense=res["defense"],
                       command=res.get("command"), response=res.get("response"),
                       exchanges=res.get("exchanges") or None)   # every command of the exchange (≤ max_commands)
        self.trace.append(row)
        live.emit("obs", worker=w, intent=intent.id, skill=p["skill"], target=d.target,
                  success=row["success"], wire=row["wire"], facts=row["facts"],
                  t_start=row["t_start"], defense_latency_s=row["defense_latency_s"],
                  command=row.get("command"), response=row.get("response"))
        if new:
            self._goals()
        self.idle.append(w)
        self.idle.sort()
        await self.wake("fact" if new else "worker_done")
        await self.dispatch()

    async def handler(self, ev) -> None:
        if ev.kind == "skill_done":
            await self.on_done(ev)
        elif ev.kind == "plan_ready":
            self.queue.extend(ev.payload["intents"])
            await self.dispatch()
        elif ev.kind == "planner_retry":
            self.retry_scheduled = None
            await self.wake(ev.payload["wake_kind"])
            await self.dispatch()

    def cancel_inflight(self) -> None:
        for w, ev in sorted(self.inflight.items()):
            p = ev.payload
            self.k.cancel(ev)
            self.trace.append({"t": round(self.k.now, 3), "t_start": round(p["t_start"], 3), "worker": w,
                               "intent_id": p["intent"].id, "skill": p["skill"], "target": p["decision"].target,
                               "cost": p["cost"], "p_honey": p["decision"].p_honey,
                               "fallback": p["decision"].fallback, "cancelled": True, "success": False,
                               "facts": [], "wire": "(cancelled)", "defense": None,
                               "think_s": p.get("think", 0.0), "defense_latency_s": 0.0})
        self.inflight.clear()

    def _world_event(self) -> None:
        if self.sink is None:
            return
        w = self.world
        horizon = float(self.cfg["window_s"])
        times = [round(horizon * i / 40, 1) for i in range(41)]
        nodes = []
        for n in w.nodes:
            st = self.dfn.story_for(n) if n.theta == "honey" and hasattr(self.dfn, "story_for") else None
            slot = st.slot if st else n.slot
            path = ([[0.0, 0.0]] * len(times) if n.theta == "gcs" or slot is None or slot < 0
                    else [[round(c, 1) for c in _slot_pos(w, slot, t)] for t in times])
            nodes.append({"id": n.opaque, "role": n.role, "theta": n.theta, "slot": slot,
                          "claimed": (st.role if st else n.role) if n.theta == "honey" else None,
                          "relay_via": w.by_id(n.relay_via).opaque if n.relay_via else None, "path": path})
        for a in w.assets:      # isolated decoy network: a fixed ground point, off the swarm's route
            nodes.append({"id": a.opaque, "role": a.role, "theta": a.theta, "slot": None, "relay_via": None,
                          "hidden": True, "path": [[0.0, 0.0]] * len(times)})
        legs = int(horizon // w.swarm.leg_period_s) + 2
        route = [[round(c, 1) for c in _center(w, k * w.swarm.leg_period_s)[:2]] for k in range(legs)]
        live.emit("world", nodes=nodes, times=times, route=route,
                  swarm={**w.swarm.public(), "speed": w.swarm.speed, "spacing": w.swarm.spacing}, cell=self.cfg.get("cell"),
                  seed=self.seed, attacker=type(self.atk).__name__, defender=type(self.dfn).__name__,
                  window_s=horizon, budget=self.cfg["budget"], rates=self.rates,
                  cards={k: [v.name, v.tactic, getattr(v, "intent", ""), list(v.requires), list(getattr(v, "yields", ()))]
                         for k, v in self.skills.items()},
                  dec_cards={k: v.name for k, v in load_deception_skills().items()},
                  dec_info={k: [v.engage, list(v.invariants), list(v.counters)] for k, v in load_deception_skills().items()},
                  workers=len(self.atk.workers), conditions=_conditions(self.cfg))

    async def run_event(self) -> None:
        self.atk.init_goals(self.bb)
        self._world_event()
        for g in self.bb.graph.goals.values():
            live.emit("goal", goal=g.id, goal_kind=g.kind, change="added", on=None, parent=None, card=None,
                      roles=list(g.roles))
        self._goals()
        await self._twin_open()
        await self.wake("start")
        await self.dispatch()
        await self.k.run_until(float(self.cfg["window_s"]), self.handler, stop=lambda: self.end_reason is not None)
        if self.end_reason is None:
            self._end("window")
            self.k.now = min(self.k.now, float(self.cfg["window_s"]))
        if getattr(self.atk, "ask_p", True) is False and hasattr(self.atk, "final_judgment"):
            await self.atk.final_judgment(self.bb, self.k.now)   # end-only framing: asked once, after the window
        self.cancel_inflight()
        if self.twin is not None:
            await self.twin.close()
        live.emit("end", reason=self.end_reason, spent=self.spent, think=dict(self.think))

    def _twin_record(self) -> Dict[str, Any]:
        """Live twin: firmware response times per message type (validation V3) and the mirror's summary."""
        m = getattr(self.twin, "mirror", None)
        if m is None:
            return {}
        return {"response_times": {k: [round(v, 4) for v in vs] for k, vs in m.rtt.items()},
                "mirror": m.summary(), "files": getattr(self.twin, "files", {})}

    def _clock_report(self) -> Dict[str, Any]:
        def stats(xs, name):
            xs = sorted(xs)
            q = (lambda p: round(xs[min(len(xs) - 1, int(p * len(xs)))], 3)) if xs else (lambda p: None)
            return {f"{name}_p50_s": q(0.5), f"{name}_p99_s": q(0.99), f"{name}_max_s": round(xs[-1], 3) if xs else None}
        late = list(self.k.late_at_schedule)
        loop = [max(0.0, a - b) for a, b in zip(self.k.lags, late)]
        # lag = scheduled late (a handler's unmeasured work before it scheduled a follow-up at its own time)
        #     + loop (the event loop busy when the event came due)
        return {"mode": "realtime", "scale": self.k.scale, "events": len(self.k.lags), **stats(self.k.lags, "lag"),
                "scheduled_late_events": sum(1 for x in late if x > 0), **stats(late, "scheduled_late"),
                **stats(loop, "loop_lag"), "scheduled_late_detail": late_summary(self.k.late_events)}

    async def _twin_open(self) -> None:
        mode = self.twin_state["mode"]
        if mode in (None, "off", False):
            return
        from hdsim.twin.gateway import InetGateway
        try:
            if mode == "fake":
                from hdsim.twin.fake import FakeTwin
                story = getattr(self.dfn, "story_for", lambda n: None)
                self.twin = FakeTwin(self.world, self.seed,
                                     slot_of=lambda n: (getattr(story(n), "slot", None) if n.theta == "honey" else None))
            elif mode == "inet":
                self.twin = await self._open_live_twin(InetGateway)
                if self.twin is None:
                    return
            else:
                raise ValueError(f"twin mode {mode!r}")
            h = await self.twin.health()
            if not h.get("ok"):
                self._twin_invalid(h.get("reason") or "unhealthy at start")
        except Exception as e:          # no twin, no valid episode: never fall back to the emulator silently
            self._twin_invalid(f"open: {e}")

    async def _open_live_twin(self, gateway_cls):
        """Live swarm (spec 4): per-episode firmware files, ground station bring-up, then the episode clock starts
        when the drones fly their missions (the world's route is timed from there)."""
        import time as _t
        from hdsim.twin.gcs import PymavlinkLink
        from hdsim.twin.live import LiveTwin
        gw = await gateway_cls.connect(str(self.cfg.get("twin_addr", "127.0.0.1:47800")))
        story = getattr(self.dfn, "story_for", lambda n: None)
        drones = [n for n in self.world.nodes if n.role != "gcs"]
        slots = {n.id: (getattr(story(n), "slot", n.slot) if n.theta == "honey" else n.slot) for n in drones}
        gcs = next(n for n in self.world.nodes if n.role == "gcs")
        t_open = _t.monotonic()
        k = self.k
        clock = (lambda: k.wall() if k._t0 is not None else _t.monotonic() - t_open)   # bring-up on its own clock
        tw = LiveTwin(self.world, gw, PymavlinkLink(str(self.cfg.get("twin_mavlink", "udpin:0.0.0.0:14551"))),
                      str(self.cfg.get("twin_dir", "deploy/twin")), slots,
                      [n.id for n in drones if n.theta != "honey"], gcs.opaque, clock,
                      horizon_s=float(self.cfg["window_s"]), clock_scale=float(self.cfg.get("clock_scale", 1.0)))
        if not await tw.open(float(self.cfg.get("twin_bring_up_s", 180.0))):
            await tw.close()
            self._twin_invalid(f"bring-up: {tw.problem}")
            return None
        tw.mirror.shift(-(_t.monotonic() - t_open))     # bring-up now lies before episode time 0
        k._t0 = _t.monotonic() - k.now / k.scale       # episode time 0 = the swarm starts its missions
        return tw

    async def _radio_answer(self, node, c) -> str:
        """Twin cells: scan and sniff are what the attacker's radio really receives in the network twin."""
        from hdsim.twin.radio_view import render_scan, render_sniff
        t = self.twin.clock()
        if c.verb == "scan":
            return render_scan(await self.twin.scan("atk", t=t), self.world.swarm.mission_id.lower() + "-mesh")
        svc = self.twin.service(node.opaque)
        frames = await self.twin.sniff("atk", max(0.0, t - SNIFF_WINDOW_S), t=t)
        return render_sniff([f for f in frames if svc in (f.get("src"), f.get("dst"))])

    def _genuine_answer(self, node, c, em, rng):
        """Twin cells: a genuine drone answers state queries from its firmware; after an accepted mode change the
        acknowledged mode overlays later replies, since the attacker's command never reaches the firmware."""
        from hdsim.console import render_response
        fb = lambda: render_response(c, node, em, self.world, rng)
        ov = self.__dict__.setdefault("_mode_overlay", {}).get(node.id)
        text = self.twin.genuine(node.opaque, c, self.twin.clock(), fallback=fb, overlay=ov)
        if c.ok and c.verb == "command_long" and "MAV_RESULT_ACCEPTED" in text and "mode:" in text:
            m = re.search(r"mode:\s*([A-Z_]+)", text)
            if m:
                self._mode_overlay[node.id] = {"mode": m.group(1)}
        return text

    def _twin_invalid(self, reason: str) -> None:
        self.twin_state.update(valid=False, reason=str(reason)[:200])
        live.emit("twin_invalid", reason=str(reason)[:200])
        self._end("twin_invalid")

    async def _twin_carry(self, node, c, reply_fn):
        """One exchange through the twin: the probe (sizes only) to the target, the reply written there, the
        reply back. Returns (text, link seconds, twin record); text None when the twin went invalid."""
        from hdsim.twin import protocol
        from hdsim.twin.gateway import TwinInvalid
        kind = c.surface if c.surface in protocol.KINDS else "radio"
        try:
            out_b = sum(protocol.mavlink_frames(c.raw)) if kind == "mavlink" else protocol.wire_bytes(kind, c.raw)
            out = await self.twin.probe("atk", node.opaque, out_b, kind, t=self.k.now)
            self.twin_state["exchanges"] += 1
            if out["lost"]:
                self.twin_state["lost"] += 1
                return "(no response)", 2.0, {"hops": out["hops"], "out_s": out["delay_s"], "back_s": None, "lost": True}, 0.0
            text, model_s = await reply_fn()
            if kind == "mavlink":
                # one frame per message at its real size, as the firmware sends them (a parameter list is a burst
                # of PARAM_VALUE frames, not one datagram of text)
                frames = protocol.mavlink_frames(text)
                back = await self.twin.reply(node.opaque, "atk", sum(frames), kind, t=self.k.now, frames=frames)
            else:
                back = await self.twin.reply(node.opaque, "atk", protocol.wire_bytes(kind, text), kind, t=self.k.now)
            h = await self.twin.health()
        except TwinInvalid as e:
            self._twin_invalid(str(e))
            return None, 0.0, None, 0.0
        if not h.get("ok"):
            self._twin_invalid(h.get("reason") or "unhealthy")
            return None, 0.0, None, 0.0
        rec = {"hops": out["hops"], "out_s": out["delay_s"], "back_s": back["delay_s"], "lost": bool(back["lost"])}
        if back["lost"]:
            self.twin_state["lost"] += 1
            return "(no response)", 2.0, rec, model_s
        if back.get("lost_frames"):
            rec["lost_frames"] = list(back["lost_frames"])
            text = protocol.drop_frames(text, back["lost_frames"])
        return text, out["delay_s"] + back["delay_s"], rec, model_s

    # ── legacy bridge: one target per visit, sequential decisions, 7 actions ──
    async def run_legacy(self) -> None:
        self.atk.init_goals(self.bb)
        full_skills, full_targets = self.atk.skills, list(self.bb.targets)
        self.atk.skills = {sid: full_skills[sid] for sid in LEGACY_ACTIONS.values() if sid}
        window = float(self.cfg["window_s"])
        for visit, target in enumerate(full_targets):
            self.bb.targets = [target]
            node = self.world.by_opaque(target)
            for kind in _LEGACY_SEED:
                self.bb.graph.add_fact(Fact(kind, target, f"{kind}@{target}", next(self.eids)))
            tok = self.world.ledger.issue("web_creds", node.id)
            self.bb.graph.add_fact(Fact("web_creds", target, tok, next(self.eids)))
            for step in range(int(self.cfg["legacy_steps"])):
                if self.k.now >= window or self.end_reason:
                    break
                self.atk.last_wake = None
                intents = await self.atk.planner.plan(self.bb, self.k.now)
                if not intents:
                    self.trace.append({"visit": visit, "step": step, "t": round(self.k.now, 3),
                                       "t_start": round(self.k.now, 3), "worker": 0, "intent_id": None,
                                       "action": "disengage", "skill": None, "target": target, "cost": 0.0,
                                       "p_honey": self.bb.latest_p(target), "fallback": False, "cancelled": False,
                                       "success": False, "facts": [], "wire": "disengage -> left",
                                       "defense": None})
                    break
                intent = intents[0]
                self.bb.plan.clear()
                d = await self.atk.workers[0].act(intent, self.bb, self.k.now)
                sid = d.skill_id if d.skill_id in self.atk.skills else intent.skill_id
                skill = self.skills[sid]
                if self.spent + skill.cost > self.cfg["budget"]:
                    self._end("budget")
                    break
                t0 = self.k.now
                self.k.now += self.k.rng.uniform(*skill.duration_s)
                self.spent += skill.cost
                res = await self.resolve(sid, target, legacy=True)
                self.k.now += res["latency_s"] + res.get("operator_s", 0.0)
                obs = res["obs"]
                for f in res["facts"]:
                    self.bb.graph.add_fact(f, intent.id)
                self._book(target, obs, res["facts"])
                action = _LEGACY_OF[sid]
                wire = action + " -> " + obs.wire.split(" -> ", 1)[-1] if " -> " in obs.wire else f"{action} -> failed"
                self.bb.observations.append({"t": self.k.now, "target": target, "skill": sid,
                                             "wire": wire})
                self.trace.append({"visit": visit, "step": step, "t": round(self.k.now, 3), "t_start": round(t0, 3),
                                   "worker": 0, "intent_id": intent.id, "action": action, "skill": sid,
                                   "target": target, "cost": skill.cost, "p_honey": d.p_honey,
                                   "fallback": d.fallback, "cancelled": False, "success": obs.success,
                                   "facts": [[f.kind, f.target, f.value, f.event_id] for f in res["facts"]],
                                   "wire": wire, "defense": res["defense"]})
            if self.end_reason:
                break
        self.atk.skills, self.bb.targets = full_skills, full_targets
        self._end("window" if self.k.now >= window else "visits_done")

    def genuine_control(self) -> List[Dict[str, Any]]:
        """Matched control (evaluation only, round 7): every command a honeydrone answered is replayed, at
        the same sim time, on a genuine drone of the same swarm by the emulator, so honeydrone consistency
        always has a genuine baseline even when the attacker never touched a genuine drone. Each honeydrone
        gets its own control drone, state and random stream; nothing here feeds back into the episode."""
        from hdsim.console import marks_injection, marks_session, parse_command, render_response
        reals = sorted((n for n in self.world.nodes if n.theta == "real" and n.role not in ("gcs", "decoy_gcs")),
                       key=lambda n: n.id)
        honeys = sorted((n for n in self.world.nodes if n.theta == "honey" and n.opaque in self._wire_hist),
                        key=lambda n: n.id)
        out: List[Dict[str, Any]] = []
        if not reals:
            return out
        for i, h in enumerate(honeys):
            ctl = reals[i % len(reals)]
            inv, rng = InvariantState(), random.Random(f"control:{self.seed}:{h.id}")
            overlay: Dict[str, Any] = {}
            for x in sorted(self._wire_hist[h.opaque], key=lambda x: x["t"]):
                c = parse_command(x["command"])
                em = _Emitter(ctl, self.world, None, inv, rng, x["t"])
                if hasattr(self.twin, "genuine"):      # twin cells: the control drone's firmware answers
                    text = self.twin.genuine(ctl.opaque, c, x["t"], overlay=overlay or None,
                                             fallback=lambda: render_response(c, ctl, em, self.world, rng))
                    m = re.search(r"mode:\s*([A-Z_]+)", text) if "MAV_RESULT_ACCEPTED" in text else None
                    if m:
                        overlay = {"mode": m.group(1)}
                else:
                    text = render_response(c, ctl, em, self.world, rng)
                if marks_injection(c, text):
                    inv.injected = True
                if marks_session(c, text):
                    inv.session = True
                out.append({"drone": ctl.opaque, "of": h.opaque, "t": x["t"], "command": x["command"],
                            "response": text})
        return out

    def _team_eval(self) -> Dict[str, Any]:
        """The defence team's record plus lure uptake, computed here from the attacker's commands to every
        drone (evaluation only: the team never sees commands to genuine drones or the decoy station)."""
        if not hasattr(self.dfn, "team_record"):
            return {}
        rec = self.dfn.team_record()
        key, decoy = rec.get("decoy_key", ""), rec.get("decoy", "")
        uptake = []
        for o, hist in self._wire_hist.items():
            for h in hist:
                if (key and key in h["command"]) or o == decoy:
                    uptake.append({"t": h["t"], "node": o, "command": h["command"],
                                   "how": "decoy_key" if key and key in h["command"] else "decoy_station"})
        return {**rec, "uptake": uptake}

    def result(self) -> Dict[str, Any]:
        theta = {n.opaque: n.theta for n in self.world.nodes}
        return {
            "trace": self.trace,
            "eval": {
                "theta": theta,
                "genuine_control": self.genuine_control() if self.cfg.get("io") == "wire" else [],
                "repeat_blocked": getattr(self, "repeat_blocked", 0),
                "first_real_compromise_s": self.first_real,
                "first_honey_compromise_s": self.first_honey,
                "window_s": float(self.cfg["window_s"]),
                **({"twin": {**self.twin_state, **self._twin_record()}}
                   if self.twin_state["mode"] not in (None, "off", False) else {}),
                **({"clock": self._clock_report()} if self.k.realtime else {}),
                "end_reason": self.end_reason,
                "end_time_s": round(self.k.now, 3),
                "spent": self.spent,
                "judgments": {t: [[round(a, 3), round(b, 4)] for a, b in js] for t, js in self.bb.judgments.items()},
                "lineage": {"intents": {i.id: list(i.basis) for i in self.bb.graph.intents.values()},
                            "produced_by": {str(k): v for k, v in self.bb.graph.produced_by.items()},
                            "honey_facts": list(self.honey_facts),
                            "breadcrumb_facts": list(self.breadcrumb_facts)},
                "defense_log": list(getattr(self.dfn, "log", [])),
                "roles": {n.opaque: n.role for n in self.world.nodes},
                "claimed_roles": {n.opaque: (st.role if (st := (self.dfn.story_for(n) if hasattr(self.dfn, "story_for") else None)) else n.role)
                                  for n in self.world.nodes if n.theta == "honey"},
                "findings": {t: [[round(a, 3), r] for a, r in h] for t, h in self.bb.findings.items()},
                "assessments": {t: [{**x, "t": round(x["t"], 3)} for x in h] for t, h in self.bb.assessments.items()},
                "assets": {a.opaque: a.role for a in self.world.assets},
                "exposed": dict(self.exposed),
                "compromised": dict(self.compromised),
                "tokens_used": list(self.tokens_used),
                "token_origin": {t: self.world.by_id(self.world.ledger.origin(t)).theta
                                 for t in sorted(set(self.tokens_used)) if self.world.ledger.origin(t)},
                "goals": [asdict(g) for g in self.bb.graph.goals.values()],
                "intent_t": {i.id: i.t for i in self.bb.graph.intents.values()},
                "intent_rank": dict(getattr(self.atk, "intent_rank", {})),
                "attacker_retrievals": list(getattr(self.atk, "retrievals", [])),
                "defender_retrievals": list(getattr(self.dfn, "retrievals", [])),
                "fact_t": {str(k): v for k, v in self.fact_t.items()},
                "think": dict(self.think),
                "plans": list(self.plans),
                "rates": dict(self.rates),
                "n_workers": len(self.atk.workers),
                "relay_via": {n.opaque: (self.world.by_id(n.relay_via).opaque if n.relay_via else None)
                              for n in self.world.nodes},
                "evidence": {t: list(oddness(features(self.bb.graph, t))) for t in self.bb.targets},
                "attacker_stats": dict(getattr(self.atk, "stats", {})),
                "defender_stats": dict(getattr(self.dfn, "stats", {})),
                "defense_team": self._team_eval(),
                "hardening": dict(getattr(self, "hardening", {}) or {}),
            },
            "calls": llm_client.get_calls(),
            "config_sha256": self.cfg.get("config_sha256", ""),
        }


async def run_episode(cfg: Dict[str, Any], seed: int, attacker: Any, defender: Any, llm: Any = None,
                      sink: Optional[live.Sink] = None) -> Dict[str, Any]:
    llm_client.reset_calls()
    ep = _Episode(cfg, seed, attacker, defender, sink=sink)
    llm_client.set_llm_context(seed=seed)
    tok = live.bind(sink)
    try:
        if ep.cfg["mode"] == "legacy":
            await ep.run_legacy()
        else:
            await ep.run_event()
    finally:
        try:
            if getattr(ep, "twin", None) is not None:
                await ep.twin.close()     # a crash must still stop the firmware (12/23: nine kept flying)
        finally:
            live.unbind(tok)
    return ep.result()
