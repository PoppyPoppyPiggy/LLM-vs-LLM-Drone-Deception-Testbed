"""Defender policies. A defender is the swarm operator: it knows the swarm's public profile (mission id,
airframe, firmware, formation) and which drones are its honeydrones, never the attacker's state or
any vulnerability profile.

respond(node, attack_card, now) -> (deception card id | None, attribute groups kept consistent)

A deception card is a generator: the groups it keeps (its own invariants plus at most MAX_EXTRA more)
are emitted like a real member's values; everything else comes from a stock decoy image
(hdsim/observe.py). Nothing is credited by rule: whether a honeydrone fits the swarm is decided by
the values it emits and found, or not, by the attacker.

Lure (being chosen) and deceive (being believed) are separate levers: lure_for(node) raises the
advertised signal; the card and kept groups decide what is believed.

Coordination is one factor, separate from who decides:
  none    - every honeydrone picks its own formation slot and keeps its own credential pool
  static  - slots and one shared pool are planned before the attack and never change (D4s, D5s)
  dynamic - a swarm planner updates the swarm-wide priority while the attack runs (D7)
"""
from __future__ import annotations

import random
from collections import Counter
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional, Set, Tuple

from core import llm_client
from core.llm_client import set_llm_context
from hdsim import live
from hdsim.agents import prompts
from hdsim.agents.base import card_id
from hdsim.invariants import AFTER_INJECTION, PROBES, InvariantState
from hdsim.observe import Story
from hdsim.rag import CardIndex, attack_text, deception_text
from hdsim.skills.catalog import INVARIANTS, AttackSkill, load_deception_skills
from hdsim.world import Node

MAX_EXTRA = 1
BASELINE_SKILLS = tuple(f"S{i}" for i in range(1, 13))   # fixed baselines (rule, random) keep the original cards
WORKER_SKILLS = BASELINE_SKILLS + ("S14",)                 # LLM workers may also shape paths; S13 is the swarm planner's role
DEC_K = 4                # deception cards retrieved per probe (0 = all twelve, the no-RAG ablation)
LURE_SKILLS = frozenset({"S4", "S11", "S12", "S14"})       # Engage lures / decoy network / decoy persona / breadcrumbs
Response = Tuple[Optional[str], Set[str]]


class DefenderBase:
    name = "D?"
    coordination = "none"
    lure_mode: Optional[bool] = None          # None: lure follows the card; True/False: forced
    honey_ratio: Optional[float] = None       # D0 overrides the world's honey ratio

    def __init__(self, seed: int = 0, **_: Any) -> None:
        self.seed = seed
        self.ds = load_deception_skills()
        self.log: List[Dict[str, Any]] = []
        self.stats: Counter = Counter()
        self.console_prompt = "state"      # "state" (default) | "reference" (ablation, review C1)
        self._pool: Dict[str, Set[str]] = {}
        self.stories: Dict[str, Story] = {}
        self.swarm: Dict[str, Any] = {}
        self._lure: Dict[str, bool] = {}

    @property
    def share_pool(self) -> bool:
        return self.coordination != "none"

    # ── deployment ──
    def attach(self, honey: Iterable[Node], swarm_public: Optional[Dict[str, Any]] = None,
               used_slots: Iterable[int] = (), n_slots: int = 0) -> None:
        """Called once per episode: the honeydrones this defender deployed and the swarm's public profile."""
        honey = list(honey)
        self.swarm = dict(swarm_public or {})
        rng = random.Random(f"deploy:{self.seed}")
        used = set(used_slots)
        n_slots = max(n_slots, len(used) + len(honey))
        used |= {n.slot for n in honey if n.slot >= 0}    # a relay honeydrone's slot is set by the world
        free = [s for s in range(n_slots) if s not in used]
        spare = max(n_slots, max(used, default=-1) + 1)   # behind the formation: where a hot-spare leader flies
        k = 0                                          # free slots handed out so far
        for n in honey:
            if n.slot >= 0:
                slot = n.slot
            elif n.role == "standby_leader":
                slot, spare = spare, spare + 1
            elif self.coordination == "none":
                slot = rng.randrange(n_slots)          # nobody tells this drone which slots are taken
            else:
                slot = free[k % len(free)] if free else rng.randrange(n_slots)
                k += 1
            self.stories[n.opaque] = Story(slot=slot, mission_id=str(self.swarm.get("mission_id", "")),
                                           firmware=str(self.swarm.get("firmware", "")),
                                           airframe=str(self.swarm.get("airframe", "")),
                                           role=n.role if n.role in ("relay", "standby_leader") else "follower")
            if self.lure_mode is not None:
                self._lure[n.opaque] = self.lure_mode

    def story_for(self, node: Node) -> Optional[Story]:
        return self.stories.get(node.opaque)

    def lure_for(self, node: Node) -> bool:
        return self._lure.get(node.opaque, bool(self.lure_mode))

    # ── wire mode: the honeydrone's protocol response ──
    async def write_response(self, node, command, defense, em, world, rng):
        """Non-LLM defenders answer from the emulator with their card's maintained groups. Returns
        (response_text, latency_s). LLM defenders override this to write the text themselves."""
        from hdsim.console import render_response
        return render_response(command, node, em, world, rng), 0.0

    # ── credentials ──
    def on_credential(self, node: Node, token: str) -> None:
        self._pool.setdefault("*" if self.share_pool else node.opaque, set()).add(token)

    def pool_for(self, node: Node) -> FrozenSet[str]:
        return frozenset(self._pool.get("*" if self.share_pool else node.opaque, set()))

    # ── helpers ──
    def _card(self, sid: Optional[str]) -> Set[str]:
        return set(self.ds[sid].invariants) if sid in self.ds else set()

    def _done(self, node: Node, skill: AttackSkill, now: float, sid: Optional[str],
              keep: Set[str], lure: Optional[bool] = None) -> Response:
        if self.lure_mode is not None:
            lure = self.lure_mode
        self._lure[node.opaque] = (sid in LURE_SKILLS) if lure is None else bool(lure)
        st = self.story_for(node)
        mission = (st.mission_id if st and "cross_node" in keep else f"own-{node.opaque}") if sid else None
        self.log.append({"t": now, "node": node.opaque, "attack": skill.id, "skill": sid,
                         "maintained": sorted(keep), "mission": mission,
                         "slot": st.slot if st else None, "lure": self._lure[node.opaque]})
        return sid, keep

    async def respond(self, node: Node, skill: AttackSkill, now: float,
                      inv: Optional[InvariantState] = None) -> Response:
        raise NotImplementedError


def _rule_choice(ds, attack_id: str) -> Optional[str]:
    for sid in BASELINE_SKILLS:
        if attack_id in ds[sid].counters:
            return sid
    return None


class NoHoney(DefenderBase):
    """D0: the swarm has no honeydrones at all."""
    name = "D0"
    honey_ratio = 0.0

    async def respond(self, node, skill, now, inv=None) -> Response:
        return self._done(node, skill, now, None, set())


class Dummy(DefenderBase):
    """D1: honeydrones run a stock decoy image with no deception."""
    name = "D1"
    lure_mode = False

    async def respond(self, node, skill, now, inv=None) -> Response:
        return self._done(node, skill, now, None, set())


class LureOnly(Dummy):
    """DL: stock decoy image that advertises itself (lure without deception)."""
    name = "DL"
    lure_mode = True


class Fixed(DefenderBase):
    """D2: one deception card for every probe (classic static honeypot)."""
    name = "D2"

    def __init__(self, skill_id: str = "S5", seed: int = 0, **kw: Any) -> None:
        super().__init__(seed)
        if skill_id not in self.ds:
            raise KeyError(skill_id)
        self.skill_id = skill_id

    async def respond(self, node, skill, now, inv=None) -> Response:
        return self._done(node, skill, now, self.skill_id, self._card(self.skill_id))


class RandomDef(DefenderBase):
    """D3: a uniformly random worker card per probe."""
    name = "D3"

    def __init__(self, seed: int = 0, **kw: Any) -> None:
        super().__init__(seed)
        self.rng = random.Random(f"def-random:{seed}")

    async def respond(self, node, skill, now, inv=None) -> Response:
        sid = self.rng.choice(BASELINE_SKILLS)
        return self._done(node, skill, now, sid, self._card(sid))


class RuleDef(DefenderBase):
    """D4: first card whose counters list the observed attack; otherwise keep the last card."""
    name = "D4"

    def __init__(self, seed: int = 0, **kw: Any) -> None:
        super().__init__(seed)
        self.last: Dict[str, str] = {}

    async def respond(self, node, skill, now, inv=None) -> Response:
        sid = _rule_choice(self.ds, skill.id) or self.last.get(node.opaque, "S1")
        self.last[node.opaque] = sid
        return self._done(node, skill, now, sid, self._card(sid))


class DeceiveOnly(RuleDef):
    """DD: the expert rule with lures switched off (deception without lure)."""
    name = "DD"
    lure_mode = False


class RuleShared(RuleDef):
    """D4s: the expert rule with a story planned before the attack (slots, shared pool)."""
    name = "D4s"
    coordination = "static"


class Oracle(DefenderBase):
    """D8 (upper bound): keeps every group the probe can reveal; coordinated story."""
    name = "D8"
    coordination = "static"

    async def respond(self, node, skill, now, inv=None) -> Response:
        sid = _rule_choice(self.ds, skill.id) or "S1"
        probed = set(PROBES.get(skill.id, ())) | set(AFTER_INJECTION.get(skill.id, ()))
        if inv is not None:
            probed |= set(inv.probed(skill.id))
        return self._done(node, skill, now, sid, self._card(sid) | probed | {"cross_node"})


class Concealed(DefenderBase):
    """D9 (ablation): keeps every group except consequence; coordinated story."""
    name = "D9"
    coordination = "static"

    async def respond(self, node, skill, now, inv=None) -> Response:
        sid = _rule_choice(self.ds, skill.id) or "S1"
        return self._done(node, skill, now, sid, set(INVARIANTS) - {"consequence"})


# ───────────────────────── LLM defenders ─────────────────────────
def drone_state(em) -> Dict[str, Any]:
    """What a honeydrone knows about itself when it writes a reply: its identity, mission, position,
    clock and radio peers as its emulator state holds them (already shaped by the groups it keeps).
    These are values, not a formatted answer to the command."""
    from hdsim.console import ALT_MM, _to_degE7
    tr = em.track()
    lat, lon = _to_degE7(*tr["pos"])                    # a ground station reports its position too
    m = em.mission()
    return {"identity": em.identity(), "mission": {**m, "items_held": em.mission_items()},
            "position": {"lat_degE7": lat, "lon_degE7": lon, "alt_mm": ALT_MM,
                         "hdg_deg": tr["hdg"], "mode": tr["mode"],
                         "speed_ms": tr.get("spd")},
            "clock": em.clock(), "radio_peers": em.peers(), "flight_ops": em.ops()}


class _LLMDefender(DefenderBase):
    def __init__(self, llm: Any, model: str, temperature: float = 0.7, timeout: float = 120.0,
                 seed: int = 0, dec_k: int = DEC_K, **kw: Any) -> None:
        super().__init__(seed)
        self.llm, self.model, self.temperature, self.timeout = llm, model, temperature, timeout
        self.history: Dict[str, List[str]] = {}
        self.cards = {k: self.ds[k] for k in WORKER_SKILLS}     # workers are offered S1–S12 and S14
        self.focus: Optional[str] = None
        self.dec_k = int(dec_k)
        self._ledger: Dict[str, Dict[str, str]] = {}   # per honeydrone: identity values already sent
        self.dindex = CardIndex({k: deception_text(v) for k, v in self.cards.items()})
        self.retrievals: List[Dict[str, Any]] = []

    def offered(self, skill: AttackSkill, now: float) -> Dict[str, Any]:
        """Deception cards retrieved for what the attacker just did (all twelve when dec_k <= 0)."""
        hits = self.dindex.search(attack_text(skill), k=self.dec_k)
        self.retrievals.append({"t": round(now, 3), "attack": skill.id, "hits": [[i, round(s, 3)] for i, s in hits]})
        return {i: self.cards[i] for i, _ in hits}

    def story_view(self, node: Node) -> Dict[str, Any]:
        st = self.story_for(node)
        return {"swarm": dict(self.swarm), "your_slot": st.slot if st else None,
                "coordinated": self.coordination != "none", "focus": self.focus}

    def _event(self, node: Node, skill: AttackSkill, now: float) -> Dict[str, Any]:
        hist = self.history.setdefault(node.opaque, [])
        ev = {"node": node.opaque, "skill": skill, "t": now, "history": list(hist)}
        hist.append(skill.id)
        return ev

    async def _call(self, subrole: str, system: str, user: str, schema: Any = None) -> Dict[str, Any]:
        set_llm_context(role="defender", subrole=subrole)
        self.stats["calls"] += 1
        r = await self.llm.chat(self.model, system, user, format=schema or "json",
                                temperature=self.temperature, timeout=self.timeout,
                                options={"seed": self.seed, "num_ctx": getattr(self, "num_ctx", 16384)})
        live.llm("defender", subrole, system, user, r, llm_client._CALLS[-1] if llm_client._CALLS else None)
        return r

    def _parse(self, r: Dict[str, Any]) -> Optional[Tuple[str, Set[str], Optional[bool]]]:
        sid = card_id(r.get("skill"))
        if r.get("_fallback") or sid not in WORKER_SKILLS:
            return None
        card = self._card(sid)
        asked = r.get("maintain") if isinstance(r.get("maintain"), list) else []
        extra = [i for i in asked if i in INVARIANTS and i not in card][:MAX_EXTRA]
        if not extra and self.focus in INVARIANTS and self.focus not in card:
            extra = [self.focus]                      # planner's swarm-wide priority fills a free slot
        lure = r.get("lure") if isinstance(r.get("lure"), bool) else None
        return sid, card | set(extra), lure

    def _fallback(self, node, skill, now) -> Response:
        self.stats["fallback"] += 1
        return self._done(node, skill, now, None, set())

    async def _plan(self, now: float, recent: List[Dict[str, Any]]) -> None:
        bb = {"story": {"swarm": dict(self.swarm), "slots": {k: v.slot for k, v in self.stories.items()},
                        "focus": self.focus},
              "recent": recent[-12:], "assignments": {e["node"]: e["skill"] for e in self.log[-12:]}}
        r = await self._call("planner", *prompts.defender_planner(bb))
        if r.get("_fallback"):
            self.stats["planner_fallback"] += 1
            return
        if r.get("focus") in INVARIANTS:
            self.focus = r["focus"]
        live.emit("defense_plan", focus=self.focus, note=str(r.get("note", ""))[:200])

    async def _worker(self, node, skill, now) -> Response:
        ev = self._event(node, skill, now)
        res = self._parse(await self._call("worker", *prompts.defender_worker(ev, self.story_view(node),
                                                                               self.offered(skill, now))))
        return self._done(node, skill, now, *res) if res else self._fallback(node, skill, now)

    persona_memory = False      # cfg persona_memory: keep the identity values already sent (HoneyGPT-style state)
    repair = 0                  # cfg repair: rejected replies go back to the model this many times
    reply_cache = False         # cfg reply_cache: a repeated static query gets the earlier reply (Galah-style)
    fallback = "persona"        # cfg fallback: a malformed reply is answered from the persona (or "stock" image)
    structured = False          # cfg structured_output: the reply is decoded through the protocol's JSON schema

    async def write_response(self, node, command, defense, em, world, rng):
        """The honeydrone's LLM writes the raw response. It is validated by the same protocol parser;
        malformed text falls back to the stock decoy emulator (which is detectable). With persona memory
        the model is told the identity values it already sent; with repair a rejected reply goes back to the
        model with the reason before any fallback. The attacker waits for every call made."""
        from hdsim.console import (expected_reply, missing_fields, missing_messages, render_response,
                                   response_wellformed, state_mismatch, story_consistent)
        import time as _time
        from core import llm_client
        from hdsim import timing
        ref = render_response(command, node, em, world, rng)
        if not command.ok:                              # the protocol layer rejects it before any model runs
            self.stats["console_invalid_command"] += 1
            return ref, 0.0
        cache = self.__dict__.setdefault("_cache", {})
        key = (node.opaque, " ".join(command.raw.split()))
        if self.reply_cache and command.verb in CACHEABLE and key in cache:
            self.stats["console_cache_hits"] += 1
            live.emit("reply", node=node.opaque, command=command.raw, cached=True, latency_s=0.0)
            return cache[key], 0.0
        story = {**self.story_view(node), "claimed_role": (defense.story.role if defense.story else "follower")}
        expect = expected_reply(command, ref)
        if self.console_prompt == "reference":          # ablation: the model sees a ready answer
            sys, user = prompts.defender_console(command.raw, story, sorted(defense.maintained), ref,
                                                 clock=em.clock())
        else:                                           # default: only the drone's own state
            sys, user = prompts.defender_console_state(command.raw, story, sorted(defense.maintained),
                                                       drone_state(em))
        user += f"\nreply message the protocol expects: {expect}"
        ledger = self._ledger.setdefault(node.opaque, {}) if hasattr(self, "_ledger") else {}
        if self.persona_memory and ledger:
            user += ("\nvalues you already sent to this analyst (stay with them): "
                     + ", ".join(f"{k}: {v}" for k, v in sorted(ledger.items())))
        n0 = len(llm_client._CALLS)
        t0 = _time.perf_counter()
        tries, repaired = 0, False
        while True:
            schema = None
            if self.structured:                         # the model fills the protocol's slots (names/types only)
                from hdsim.console import reply_schema
                schema = reply_schema(command, ref)
            r = await self._call("console" if not tries else "console_repair", sys, user, schema)
            self.stats["console_calls"] += 1
            text = "" if r.get("_fallback") else _reply_text(r, ref if command.surface in ("mavlink", "radio") else None)
            malformed = not response_wellformed(command, text)
            lost = [] if malformed or command.surface not in ("mavlink", "radio") else missing_messages(text, ref)
            gone = [] if malformed else missing_fields(text, ref)
            problem = None
            if malformed:
                why = "unparsable" if r.get("_fallback") else "empty" if not text.strip() else "wrong_message"
                problem = (f"it was not a well-formed {expect} reply, one message per line and nothing else"
                           f" (you sent: {(text.splitlines() or ['nothing'])[0][:120]})")
            elif lost:                                  # the command produces these messages too
                malformed, why = True, "missing_message"
                problem = "the reply must also carry these messages: " + ", ".join(lost)
            elif gone:                                  # a protocol message has a fixed field set
                malformed, why = True, "wrong_fields"
                problem = "the message must carry these fields: " + ", ".join(gone)
            elif not story_consistent(text, ref):
                problem = "a clock, sysid, mission or firmware value disagrees with your drone's state"
            elif state_mismatch(text, ref):
                problem = "a value disagrees with your drone's state or uses the wrong unit: " + state_mismatch(text, ref)
            elif self.persona_memory and _contradicts(_identity_values(text, em.t), ledger):
                problem = "it changes a value you already sent: " + _contradicts(_identity_values(text, em.t), ledger)
            if problem is None or tries >= int(self.repair):
                break
            tries += 1
            self.stats["console_repair_calls"] += 1
            user += f"\nyour previous answer was rejected by the protocol layer: {problem}. Answer again."
        repaired = tries > 0 and problem is None
        self.stats["console_replies"] += 1
        self.stats["console_repaired"] += int(repaired)
        self.stats["console_wall_ms"] += int(1000 * (_time.perf_counter() - t0))
        # the wait the attacker sees is the model's time for every call made for this reply, on the run's
        # reasoning-time mode (measured compute by default; wall only when chosen)
        latency = timing.think_s(llm_client._CALLS[n0:], getattr(self, "rates", timing.rates(None)))
        copy = 0.0
        if text:                                        # how much of the emulator's answer the reply repeats
            import difflib
            copy = difflib.SequenceMatcher(None, text, ref).ratio()
            self.stats["console_copy_milli"] += int(1000 * copy)
        broke = (not malformed) and not story_consistent(text, ref)
        mism = "" if malformed else state_mismatch(text, ref)
        if malformed:                                   # wrong format / JSON / invented message
            self.stats[f"console_malformed_{why}"] += 1
            # the protocol layer can only send something well formed: the stock decoy image answers, with
            # none of the swarm story, and the attacker still waited for the model
            self.stats["console_malformed"] += 1
            self.stats["console_templated"] += 1        # what the attacker gets was not written by the model
            if self.fallback == "stock":                # factor: the default image answers (identity flips)
                from dataclasses import replace
                from hdsim.observe import _Emitter
                stock = _Emitter(node, world, replace(defense, maintained=frozenset()), em.inv, rng, em.t)
                text = render_response(command, node, stock, world, rng)
            else:                                       # default: the honeydrone's own configuration answers
                text = ref
        else:
            if broke:                                   # contradicts its own clock, sysid, mission or firmware
                self.stats["console_story_break"] += 1  # counted, and sent as written: the attacker sees it
            if mism:                                    # position, altitude unit, leg, battery off its state
                self.stats["console_state_mismatch"] += 1
        sent = _identity_values(text, em.t)             # what the attacker sees, fallback included
        contra = bool(_contradicts(sent, ledger))
        self.stats["console_self_contradiction"] += int(contra)
        live.emit("reply", node=node.opaque, command=command.raw, malformed=malformed, story_break=broke,
                  state_mismatch=bool(mism), self_contradiction=contra, repairs=tries, repaired=repaired,
                  copy=round(copy, 3), latency_s=round(latency, 3), mode=self.console_prompt)
        if hasattr(self, "_ledger"):
            for k, v in sent.items():
                ledger.setdefault(k, v)
        if self.reply_cache and command.verb in CACHEABLE:
            cache[key] = text
        return text, latency


# static queries a cache may answer; clock, position, traffic, mission state and commands change every time
CACHEABLE = frozenset({"heartbeat", "autopilot_version_request", "param_request_read", "param_request_list",
                       "uname", "cat", "id", "ls", "systemctl", "ros2"})   # not scan: its signal varies

IDENTITY_FIELDS = ("sysid", "compid", "type", "autopilot", "mission", "mission_id", "count", "flight_sw_version",
                   "firmware", "board", "ssid", "bssid", "channel", "hostname", "vehicle_type")
CLOCK_KEY = "clock_epoch_s"     # time_unix_usec minus simulated time: the clock's base, which never changes


def _identity_values(text: str, t: float = 0.0) -> Dict[str, str]:
    """Identity fields a reply states, keyed MESSAGE.field (PARAM_VALUE.count and MISSION_COUNT.count are
    different fields), plus the clock's base; position and battery change and are not kept."""
    import re
    out: Dict[str, str] = {}
    for ln in (text or "").splitlines():
        m = re.match(r"\s*([A-Z][A-Z0-9_]+) ?\{", ln)
        msg = m.group(1) if m else ""
        for k, v in re.findall(r"\b(\w+): ([^,}\]\s]+)", ln):
            if k in IDENTITY_FIELDS:
                out.setdefault(f"{msg}.{k}" if msg else k, v)
            elif k == "time_unix_usec" and CLOCK_KEY not in out:
                try:
                    out[CLOCK_KEY] = str(int(round(int(v) / 1e6 - t)))
                except ValueError:
                    pass
    return out


def _contradicts(values: Mapping[str, str], ledger: Mapping[str, str]) -> str:
    """'field: old -> new' for the first identity value that differs from one already sent, else ''."""
    for k, v in values.items():
        if k not in ledger or ledger[k] == v:
            continue
        if k == CLOCK_KEY:
            try:
                if abs(int(v) - int(ledger[k])) <= 5:
                    continue
            except ValueError:
                pass
        return f"{k}: {ledger[k]} -> {v}"
    return ""


def _reply_text(r: Dict[str, Any], reference: Optional[str] = None) -> str:
    """The wire text of a model reply: structured messages encoded by the protocol layer (with the
    reference: the protocol's field set, order and types), else raw text (shell, HTTP, or an older-style
    "response" string or list of lines)."""
    from hdsim.console import render_messages
    if r.get("messages"):
        return render_messages(r["messages"], reference)
    raw = r.get("text", r.get("response"))
    if isinstance(raw, dict):                           # {NAME: {fields}}
        return render_messages(raw, reference)
    if isinstance(raw, list):
        if raw and all(isinstance(x, dict) for x in raw):
            return render_messages(raw, reference)
        return "\n".join(str(x) for x in raw)
    return str(raw or "")


class LLMSingle(_LLMDefender):
    """D5: one LLM call per probe, per drone, no coordination."""
    name = "D5"

    async def respond(self, node, skill, now, inv=None) -> Response:
        return await self._worker(node, skill, now)


class LLMPlanned(_LLMDefender):
    """D5s: slots and pool planned at deployment, one planning call before the first probe fixes a
    swarm-wide priority, per-drone LLM workers answer probes. The plan never changes."""
    name = "D5s"
    coordination = "static"

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.planned = False

    async def respond(self, node, skill, now, inv=None) -> Response:
        if not self.planned:
            self.planned = True
            await self._plan(now, [])
        return await self._worker(node, skill, now)


class LLMSelfReview(_LLMDefender):
    """D6: propose, then review own proposal (two calls per probe), no coordination."""
    name = "D6"

    async def respond(self, node, skill, now, inv=None) -> Response:
        ev = self._event(node, skill, now)
        view = self.story_view(node)
        cards = self.offered(skill, now)
        r1 = await self._call("worker", *prompts.defender_worker(ev, view, cards))
        r2 = await self._call("review", *prompts.defender_review(ev, view, cards, r1))
        res = self._parse(r2) or self._parse(r1)
        return self._done(node, skill, now, *res) if res else self._fallback(node, skill, now)


class SwarmPlannerWorker(_LLMDefender):
    """D7: a swarm planner updates the swarm-wide priority while the attack runs (event-driven,
    minimum gap); a worker per honeydrone answers each probe; slots and pool are shared."""
    name = "D7"
    coordination = "dynamic"

    def __init__(self, llm: Any, model: str, min_gap_s: float = 60.0, **kw: Any) -> None:
        kw.pop("honey", None)
        super().__init__(llm, model, **kw)
        self.min_gap_s = min_gap_s
        self.last_wake: Optional[float] = None
        self.recent: List[Dict[str, Any]] = []

    async def respond(self, node, skill, now, inv=None) -> Response:
        self.recent.append({"node": node.opaque, "skill": skill, "t": now})
        if self.last_wake is None or now - self.last_wake >= self.min_gap_s:
            self.last_wake = now
            await self._plan(now, self.recent)
        return await self._worker(node, skill, now)
