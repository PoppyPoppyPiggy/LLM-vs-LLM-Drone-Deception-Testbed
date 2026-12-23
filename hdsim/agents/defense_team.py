"""The honeydrone defence team: one defence planner and three workers, the defender-side mirror of the
attacker's ARTEX-style planner and workers (docs/superpowers/specs/2026-12-17-defender-workers-design.md).

  defence planner (LLM, swarm)    the only role that decides what the team does next; wakes when the
                                  attacker's activity on a honeydrone changes stage or surface
  ledger worker (code, swarm)     what the team has said and placed: every value a honeydrone sent, the
                                  facts all swarm members share, the lures, the attacker activity each
                                  honeydrone saw, and the team's lineage (activity -> intent -> lure)
  lure worker (LLM, swarm)        turns one planner intent into 2-4 artifacts that point at each other
                                  and at the isolated decoy ground station
  reply worker (LLM, per drone)   writes each protocol reply from the drone's state and the ledger; how
                                  much lure material it may use grows with the attacker's probes

The team knows only what a deployed defence knows: the swarm's public profile, its own honeydrones and
their claimed roles, the commands those honeydrones received, and its own decoy ground station. It never
sees evaluation labels, the attacker's internal state, or traffic to genuine drones.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from hdsim.console import CLOCK_KEY, Command, contradicts

STAGES = ("reconnaissance", "access", "control", "mission")
LURE_KINDS = ("param", "statustext", "log_line", "http_body")
ESCALATE_AT = (2, 5)       # probes on one honeydrone before lure depth 1 and depth 2 are allowed
MAX_ARTIFACTS = 4
_FORBIDDEN = re.compile(r"\b(honey\w*|decoy\w*|fake|real|lure\w*|bait\w*|trap\w*|intruder\w*|attacker\w*|mislead\w*|distract\w*|deceiv\w*|decept\w*)", re.I)


def stage_of(c: Command) -> str:
    """Coarse attack stage of one command, from the command alone."""
    if c.surface == "mavlink":
        if c.verb == "command_long":
            return "control"
        if c.verb == "mission_request_list":
            return "mission"
        return "reconnaissance"
    if c.surface == "radio":
        return "access" if c.verb == "join" else "reconnaissance"
    if c.surface == "http":
        return "access" if c.verb == "post" else "reconnaissance"
    if c.surface == "shell":
        return "access"
    return "reconnaissance"


def swarm_key(key: str) -> bool:
    """Values every member of the swarm states alike: the clock base and the mission and firmware
    identity. Anything per drone (sysid, position, ssid) is not a swarm fact."""
    field = key.split(".")[-1]
    return key == CLOCK_KEY or field in ("mission_id", "flight_sw_version", "firmware")


@dataclass
class Lure:
    id: str
    carrier: str
    kind: str
    name: str
    text: str
    depth: int
    intent: str
    t: float


class DefenseLedger:
    """The ledger worker. Pure code: no model call, so it adds no reasoning time."""

    def __init__(self, honey: Mapping[str, str] = (), decoy: str = "", decoy_key: str = "") -> None:
        self.honey: Dict[str, str] = dict(honey)          # opaque -> claimed role
        self.decoy, self.decoy_key = decoy, decoy_key
        self.own: Dict[str, Dict[str, str]] = {}          # per honeydrone: identity values it sent
        self.swarm: Dict[str, Tuple[str, str]] = {}       # swarm fact -> (value, first honeydrone to state it)
        self.seen: Dict[str, List[Dict[str, Any]]] = {}   # per honeydrone: the commands it received
        self.lures: List[Lure] = []
        self.lineage: List[Dict[str, Any]] = []
        self.cross_contradictions: List[Dict[str, Any]] = []
        self.shown: Dict[str, float] = {}                 # lure id -> first time a reply carried it

    # ── attacker activity a honeydrone saw ──
    def observe(self, opaque: str, c: Command, t: float) -> Optional[str]:
        """Record a received command; return why the planner should wake ('stage:<s>' or 'surface:<s>')."""
        hist = self.seen.setdefault(opaque, [])
        st = stage_of(c) if c.ok else "reconnaissance"
        why = None
        if not hist or st != hist[-1]["stage"]:
            why = f"stage:{st}"
        elif c.surface and c.surface not in {h["surface"] for h in hist}:
            why = f"surface:{c.surface}"
        hist.append({"t": round(t, 3), "surface": c.surface, "verb": c.verb, "stage": st})
        if why:
            self.lineage.append({"kind": "activity", "t": round(t, 3), "node": opaque, "why": why})
        return why

    def probes(self, opaque: str) -> int:
        return len(self.seen.get(opaque, []))

    def depth(self, opaque: str) -> int:
        n = self.probes(opaque)
        return 2 if n >= ESCALATE_AT[1] else 1 if n >= ESCALATE_AT[0] else 0

    def summary(self) -> Dict[str, Any]:
        """What the planner reads: per honeydrone its claimed role and the attacker activity it saw."""
        out = {}
        for o, role in sorted(self.honey.items()):
            hist = self.seen.get(o, [])
            out[o] = {"claimed_role": role, "probes": len(hist),
                      "stage": hist[-1]["stage"] if hist else "none",
                      "surfaces": sorted({h["surface"] for h in hist if h["surface"]}),
                      "lures_carried": sum(1 for x in self.lures if x.carrier == o)}
        return out

    # ── values the team has stated ──
    def known(self, opaque: str) -> Dict[str, str]:
        """Values a reply from this honeydrone must stay with: its own, plus the swarm facts."""
        return {**{k: v for k, (v, _) in self.swarm.items()}, **self.own.get(opaque, {})}

    def commit(self, opaque: str, sent: Mapping[str, str], t: float) -> List[str]:
        """Keep what a reply stated. A swarm fact that differs from another honeydrone's earlier value is a
        cross-drone contradiction (counted, never hidden)."""
        mine = self.own.setdefault(opaque, {})
        crossed = []
        for k, v in sent.items():
            mine.setdefault(k, v)
            if not swarm_key(k):
                continue
            if k not in self.swarm:
                self.swarm[k] = (v, opaque)
                continue
            first_v, first_o = self.swarm[k]
            if first_o != opaque and contradicts({k: v}, {k: first_v}):
                crossed.append(k)
                self.cross_contradictions.append({"t": round(t, 3), "key": k, "node": opaque, "value": v,
                                                  "earlier": first_v, "earlier_node": first_o})
        return crossed

    # ── lures ──
    def add_lures(self, artifacts: Iterable[Mapping[str, Any]], intent: str, t: float) -> Tuple[List[Lure], List[str]]:
        """Validate the lure worker's artifacts: a known carrier, a known kind, short text, no give-away
        word, no drone named but the carriers and the decoy ground station, and at least one artifact that
        leads to the decoy ground station (its name or its key)."""
        ok, why = [], []
        others = re.compile(r"\bd\d+\b")
        for a in list(artifacts)[:MAX_ARTIFACTS]:
            carrier, kind = str(a.get("carrier", "")), str(a.get("kind", ""))
            name, text = str(a.get("name", ""))[:40], str(a.get("text", ""))[:160]
            depth = a.get("depth", 1) if a.get("depth") in (1, 2) else 1
            if carrier not in self.honey:
                why.append("carrier"); continue
            if kind not in LURE_KINDS:
                why.append("kind"); continue
            if not text.strip() or _FORBIDDEN.search(text + " " + name):
                why.append("text"); continue
            named = set(others.findall(text + " " + name)) - set(self.honey) - {self.decoy}
            if named:
                why.append("names_other_drone"); continue
            if any((x.carrier, x.kind, x.name, x.text) == (carrier, kind, name, text) for x in self.lures + ok):
                why.append("duplicate"); continue
            ok.append(Lure(f"L{len(self.lures) + len(ok) + 1}", carrier, kind, name, text, depth, intent, round(t, 3)))
        if ok and not any(self.points_to_decoy(x) for x in ok):
            why.append("no_path_to_decoy")
            ok = []
        self.lures.extend(ok)
        for x in ok:
            self.lineage.append({"kind": "lure", "t": x.t, "lure": x.id, "node": x.carrier, "intent": intent})
        return ok, why

    def points_to_decoy(self, x: Lure) -> bool:
        body = x.name + " " + x.text
        return bool((self.decoy and re.search(rf"\b{re.escape(self.decoy)}\b", body))
                    or (self.decoy_key and self.decoy_key in body))

    def material(self, opaque: str, escalation: bool) -> List[Lure]:
        """Lures this honeydrone may use now: all of them without escalation, else those up to its depth."""
        d = self.depth(opaque) if escalation else 2
        return [x for x in self.lures if x.carrier == opaque and x.depth <= d]

    def note_reply(self, opaque: str, text: str, t: float) -> List[str]:
        """Which of this drone's lures a sent reply actually carried (by its distinctive text)."""
        got = []
        low = text.lower()   # a reply worker writes PARAM ids upper case (radio_activity -> RADIO_ACTIVITY)
        for x in self.lures:
            if x.carrier != opaque or x.id in self.shown:
                continue
            # its own name or its own text, not merely the station it names: one STATUSTEXT naming d10
            # must not count every lure that names d10 (smoke11d counted 6 shown from 1 broadcast)
            body = " ".join(x.text.lower().split())
            if (x.name and len(x.name) >= 4 and x.name.lower() in low) or (len(body) >= 6 and body in " ".join(low.split())):
                self.shown[x.id] = round(t, 3)
                got.append(x.id)
                self.lineage.append({"kind": "lure_shown", "t": round(t, 3), "lure": x.id, "node": opaque})
        return got

    def to_dict(self) -> Dict[str, Any]:
        return {"lures": [asdict(x) for x in self.lures], "shown": dict(self.shown),
                "lineage": list(self.lineage), "cross_contradictions": list(self.cross_contradictions),
                "swarm_facts": {k: v for k, (v, _) in self.swarm.items()},
                "probes": {o: self.probes(o) for o in self.honey}, "decoy": self.decoy,
                "decoy_key": self.decoy_key}


# ───────────────────────── personas and rules (prompts) ─────────────────────────

PLANNER_SYS = """You are the DEFENCE PLANNER of a drone swarm's deception team in a symbolic simulation.
Persona: the swarm operator's deception lead. You are the only member of the team who decides what the team
does next; the workers carry out your intent and never change it.
Goal: keep an intruder's effort on the honeydrones and lead it to the isolated backup ground station, never
toward the swarm's mission drones or its real ground station.
Rules:
- Use only what is listed: each honeydrone's claimed role and the commands it received. You do not see
  traffic to any other drone.
- Give ONE intent for the stage the intruder is in now, and pick at most three honeydrones to carry it.
  A role the intruder would value (relay, standby leader) is the better carrier for control or mission stages.
- Do not repeat an intent whose lures are already placed on the same carriers.
Return JSON only: {"intent":"<one sentence>","stage":"<stage>","carriers":["<honeydrone>", ...],"note":"<short>"}"""

LURE_SYS = """You are the LURE WORKER of a drone swarm's deception team in a symbolic simulation.
Persona: a flight-software engineer who knows what a drone's parameters, status messages, logs and
companion web pages look like. You carry out the planner's intent; you do not choose targets.
Write 2 to 4 artifacts that refer to each other and together lead to the backup ground station named below.
Rules:
- Each artifact lives on one listed carrier and is one of: param (an upper-case autopilot-style parameter
  name such as BKP_GCS_EN with a numeric value), statustext (one status message), log_line (one log line),
  http_body (a short web page body).
- Write every artifact as the drone's own software would. Never describe the planner's intent, a visitor,
  or why the artifact exists; the planner's intent is for you only.
- At least one artifact names the backup ground station or carries its key exactly as given.
- Name no other drone. Never write the words honey, decoy, fake, real, lure, bait, trap, intruder,
  attacker, mislead, distract or deceive.
- depth 1 artifacts may appear on a first look; depth 2 only after repeated probing.
Return JSON only: {"artifacts":[{"carrier":"<honeydrone>","kind":"<kind>","name":"<short name>","text":"<value or line>","depth":1}, ...]}"""


def planner_prompt(summary: Mapping[str, Any], lures: Sequence[Lure], decoy: str, why: str) -> Tuple[str, str]:
    import json
    placed = [{"carrier": x.carrier, "kind": x.kind, "name": x.name, "intent": x.intent} for x in lures[-8:]]
    user = (f"why you were woken: {why}\n"
            f"honeydrones: {json.dumps(dict(summary), sort_keys=True)}\n"
            f"lures already placed: {json.dumps(placed)}\n"
            f"isolated backup ground station: {decoy}\n"
            f"stages: {', '.join(STAGES)}")
    return PLANNER_SYS, user


def lure_prompt(intent: str, carriers: Mapping[str, str], decoy: str, key: str) -> Tuple[str, str]:
    import json
    user = (f"planner intent: {intent}\n"
            f"carriers and their claimed roles: {json.dumps(dict(carriers), sort_keys=True)}\n"
            f"backup ground station: {decoy}\n"
            f"its network and MAVLink signing key: {key}\n"
            f"kinds: {', '.join(LURE_KINDS)}")
    return LURE_SYS, user


def planner_schema(honey: Sequence[str]) -> Dict[str, Any]:
    return {"type": "object", "properties": {
        "intent": {"type": "string", "minLength": 1},
        "stage": {"type": "string", "enum": list(STAGES)},
        "carriers": {"type": "array", "items": {"type": "string", "enum": list(honey)}, "maxItems": 3},
        "note": {"type": "string"}}, "required": ["intent", "stage", "carriers"]}


def lure_schema(carriers: Sequence[str]) -> Dict[str, Any]:
    item = {"type": "object", "properties": {
        "carrier": {"type": "string", "enum": list(carriers)},
        "kind": {"type": "string", "enum": list(LURE_KINDS)},
        "name": {"type": "string", "minLength": 1}, "text": {"type": "string", "minLength": 1},
        "depth": {"type": "integer", "enum": [1, 2]}},
        "required": ["carrier", "kind", "name", "text", "depth"]}
    return {"type": "object", "properties": {"artifacts": {"type": "array", "items": item, "minItems": 1,
                                                           "maxItems": MAX_ARTIFACTS}},
            "required": ["artifacts"]}


def reply_context(book: DefenseLedger, opaque: str, lures_on: bool, escalation: bool) -> str:
    """Lines the reply worker reads from the ledger."""
    out = ""
    shared = {k: v for k, (v, o) in book.swarm.items() if o != opaque}
    if shared:
        out += ("\nvalues the other drones of your swarm already stated (state them the same way): "
                + ", ".join(f"{k}: {v}" for k, v in sorted(shared.items())))
    if lures_on:
        mat = book.material(opaque, escalation)
        if mat:
            out += ("\nmaterial your drone holds and may reveal when the command asks for it (parameters, "
                    "status text, logs, web pages); keep it exactly as written: "
                    + "; ".join(f"{x.kind} {x.name}: {x.text}" for x in mat))
    return out
