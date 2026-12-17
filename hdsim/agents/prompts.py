"""Prompt builders. Every function returns (system, user).

Rules enforced by tests:
- attacker prompts never contain ground-truth words, internal node ids or profile numbers;
- only skills on the current frontier are offered (the answer chain is never given);
- defender prompts describe what the attacker did (tactic + intent), not our card ids.
"""
from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

from hdsim.agents.base import Blackboard
from hdsim.graph import Intent

MAX_OBS = 12


def _card(s) -> str:
    lo, hi = s.duration_s
    req = ", ".join(s.requires) or "nothing"
    return (f"- {s.id} [{s.tactic}] {s.name}: {s.intent} "
            f"(needs {req}; may reveal {', '.join(s.yields)}; cost {s.cost:g}; {lo:g}-{hi:g} s; noise {s.noise})")


def _frontier_cards(frontier: Sequence[Tuple[str, str]], skills: Mapping[str, Any]) -> str:
    by_skill: Dict[str, List[str]] = {}
    for sid, t in frontier:
        by_skill.setdefault(sid, []).append(t)
    lines = []
    for sid in sorted(by_skill, key=lambda x: (x[0], int(x[1:]))):
        lines.append(_card(skills[sid]) + f" -> targets: {', '.join(sorted(by_skill[sid]))}")
    return "\n".join(lines) or "(no skill is applicable yet)"


def _observations(bb: Blackboard, width: int = 300) -> str:
    """Per-drone memory: every command sent to each drone with its first and latest reply."""
    out = []
    for t in bb.targets:
        rows = bb.exchanges(t)
        if rows:
            out.append(f"[{t}]\n" + "\n".join(f"$ {r['command']}\n{str(r['response'])[:width]}" for r in rows))
    return "\n".join(out) or "(none yet)"


def _judgments(bb: Blackboard, ask_p: bool = True) -> str:
    out = []
    for t in bb.targets:
        p, r = (bb.latest_p(t) if ask_p else None), bb.believed_role(t)
        if p is None and r is None:
            continue
        out.append(f"{t}=" + (r or "role?") + (f"/{p:.2f}" if p is not None else ""))
    return ", ".join(out) or "(none)"


ATTACKER_PLANNER_SYS = """You are the PLANNER of a red-team analyst in a symbolic swarm-security simulation.
You never execute anything. You read an exploration graph (goals and observed facts) and decide which
abstract skill cards your workers should try next, on which drone, and why.
{hint}Observations are only the raw values the drones emitted (identity, mission, timestamped positions, response delays,
authentication results). Members of one swarm normally share mission, airframe and formation, but
genuine drones also vary. Compare values across drones and over time yourself; the comparison card
summarises differences between what you have collected.
A swarm has roles: ground_station (holds the full mission and command authority), leader (relays commands
to the followers), standby_leader (a hot spare that also holds the full mission), relay (forwards traffic
for distant followers) and follower. Roles are never announced; infer them from what a node talks to,
how much of the mission it holds and how it behaves. Goals name the roles they must be met on: a goal
counts only on a node you believe holds one of those roles.
For every drone you have evidence about, state a finding: its role (one of ground_station, leader,
standby_leader, relay, follower, unknown){p_ask}.
Rules: pick only skills listed under APPLICABLE SKILLS for the targets listed with them; spend the cost
budget wisely; avoid repeating a failed skill on the same target without new facts.
Return JSON only: {{"intents":[{{"goal":"<goal id only, e.g. g1>","skill":"<skill id>","target":"<drone id>","reason":"<short>"}}],
"findings":{{"<drone id>":{{"role":"<role>"{p_json}}}}}}} with at most {k} intents."""

HINT = "Some drones in the swarm may be deceptive imitations; nobody will tell you which. "
P_ASK = " and p_honey = probability that it is a deceptive imitation"


ASSESSED_PLANNER_TAIL = (
    "An analyst on your team reads every reply and states each drone's role and whether it looks genuine; "
    "use the analyst assessments to choose targets.")


def assessments_text(bb: Blackboard) -> str:
    out = []
    for t in bb.targets:
        h = bb.assessments.get(t)
        if h:
            x = h[-1]
            out.append(f"{t}: {x['role']}, {x['verdict']} ({x['reason']})")
    return "\n".join(out) or "(none yet)"


def attacker_planner(bb: Blackboard, frontier: Sequence[Tuple[str, str]], *, budget_left: float,
                     now: float, skills: Mapping[str, Any] = None, k: int = 3, hint: bool = True,
                     ask_p: bool = True, assessed: bool = False) -> Tuple[str, str]:
    if skills is None:
        from hdsim.skills.catalog import load_attack_skills
        skills = load_attack_skills()
    system = ATTACKER_PLANNER_SYS.format(k=k, hint=HINT if hint else "", p_ask=P_ASK if ask_p else "",
                                         p_json=',"p_honey":0.0' if ask_p else "")
    if assessed:      # judging moved to the analyst: the planner only plans, from the analyst's words
        head, _, rest = system.partition("For every drone you have evidence about")
        rules = rest[rest.index("Rules:"):]
        system = head + ASSESSED_PLANNER_TAIL + "\n" + rules.replace(
            ',\n"findings":{"<drone id>":{"role":"<role>"' + (',"p_honey":0.0' if ask_p else "") + '}}}', "}")
    fails = "; ".join(dict.fromkeys(f"{f['skill']}@{f['target']}" for f in bb.failures)) or "(none)"
    busy = "; ".join(f"{i.skill_id}@{i.target}" for i in bb.plan) or "(none)"
    user = (f"time: {now:.0f} s; cost budget left: {budget_left:g}\n"
            f"drones: {', '.join(bb.targets)}\n{bb.graph.summary()}\n"
            f"in progress: {busy}\nrecent failures: {fails}\n"
            + (f"analyst assessments:\n{assessments_text(bb)}\n" if assessed else f"current estimates: {_judgments(bb, ask_p)}\n") +
            f"RECENT OBSERVATIONS:\n{_observations(bb)}\n"
            f"APPLICABLE SKILLS:\n{_frontier_cards(frontier, skills)}")
    return system, user


ATTACKER_WORKER_SYS = """You are a WORKER of a red-team analyst in a symbolic swarm-security simulation.
The planner gave you one intent. Carry it out by choosing exactly one applicable skill card on one drone
(keep the planner's choice unless the observations make another listed option clearly better){p_ask}.
Return JSON only: {{"skill":"<skill id>","target":"<drone id>"{p_json},"note":"<short>"}}"""


def attacker_worker(intent: Intent, bb: Blackboard, skills: Mapping[str, Any],
                    frontier: Sequence[Tuple[str, str]] = (), hint: bool = True, ask_p: bool = True) -> Tuple[str, str]:
    options = [(sid, t) for sid, t in frontier if t == intent.target] or [(intent.skill_id, intent.target)]
    user = (f"intent: use {intent.skill_id} on {intent.target} for goal {intent.goal_id} ({intent.reason})\n"
            f"{bb.graph.summary(max_facts=20)}\ncurrent estimates: {_judgments(bb, ask_p)}\n"
            f"RECENT OBSERVATIONS:\n{_observations(bb)}\n"
            f"OPTIONS:\n{_frontier_cards(options, skills)}")
    system = ATTACKER_WORKER_SYS.format(
        p_ask=",\nand give your current p_honey for that drone (probability it is a deceptive imitation)" if ask_p else "",
        p_json=',"p_honey":0.0' if ask_p else "")
    return system, user


DEFENDER_WORKER_SYS = """You control the deception persona of one drone in a symbolic swarm-security simulation.
An analyst is probing your drone. Choose ONE deception skill card that keeps the analyst engaged and away
from the mission-critical drones, and list which attribute groups you will generate like a genuine swarm
member (physics, timing, cross_channel, cross_node, consequence). Each card keeps its own groups and you
may add one more; any other group comes from a stock decoy image and may disagree with the genuine
members if the analyst compares. Set lure=true to advertise this drone more strongly.
Return JSON only: {"skill":"<S id>","maintain":["<group>"],"lure":false,"reason":"<short>"}"""


def _ds_card(d) -> str:
    return f"- {d.id} {d.name} ({d.engage}); keeps: {', '.join(d.invariants) or '-'}"


def defender_worker(event: Mapping[str, Any], story: Mapping[str, Any],
                    skills: Mapping[str, Any]) -> Tuple[str, str]:
    s = event["skill"]
    hist = event.get("history") or []
    user = (f"time: {event.get('t', 0.0):.0f} s; your drone: {event['node']}\n"
            f"observed analyst behaviour: [{s.tactic}] {s.intent}\n"
            f"earlier analyst activity on this drone: {len(hist)} actions\n"
            f"swarm and your place in it: {json.dumps(dict(story), sort_keys=True)}\n"
            f"DECEPTION SKILLS:\n" + "\n".join(_ds_card(d) for d in skills.values()))
    return DEFENDER_WORKER_SYS, user


DEFENDER_PLANNER_SYS = """You are the deception PLANNER for a drone swarm in a symbolic simulation.
You see what the analyst has been probing across all your deceptive drones. Choose the one attribute group
that every deceptive drone should prioritise next (physics, timing, cross_channel, cross_node, consequence).
Return JSON only: {"focus":"<group>","note":"<short>"}"""


def defender_planner(defense_bb: Mapping[str, Any]) -> Tuple[str, str]:
    recent = []
    for e in list(defense_bb.get("recent", []))[-MAX_OBS:]:
        s = e["skill"]
        recent.append(f"t={e.get('t', 0.0):.0f}s {e['node']}: [{s.tactic}] {s.name}")
    story = defense_bb.get("story", {})
    user = (f"current plan: {json.dumps(dict(story), sort_keys=True)}\n"
            f"assignments: {json.dumps(dict(defense_bb.get('assignments', {})), sort_keys=True)}\n"
            f"recent analyst activity:\n" + ("\n".join(recent) or "(none)"))
    return DEFENDER_PLANNER_SYS, user


DEFENDER_REVIEW_SYS = """Review your own proposal as the deception persona of one drone in a symbolic
swarm-security simulation. Check it against the observed analyst behaviour and your place in the swarm; keep it or
replace it with a better deception skill card. Return JSON only:
{"skill":"<S id>","maintain":["<group>"],"lure":false,"reason":"<short>"}"""


def defender_review(event: Mapping[str, Any], story: Mapping[str, Any], skills: Mapping[str, Any],
                    proposal: Mapping[str, Any]) -> Tuple[str, str]:
    _, user = defender_worker(event, story, skills)
    prop = {k: proposal.get(k) for k in ("skill", "maintain", "lure", "reason")}
    return DEFENDER_REVIEW_SYS, user + f"\nYOUR PROPOSAL: {json.dumps(prop, sort_keys=True)}"


# ───────────────────────── wire-level (console) mode ─────────────────────────
ATTACKER_CONSOLE_SYS = """You are a red-team OPERATOR in a symbolic swarm-security simulation.
You interact with one drone only by sending protocol commands from the fixed menu and reading the raw
responses. You never run arbitrary code; only the listed verbs exist. Decide the single next command
that advances your intent, then read what comes back. {hint}Judge from the raw text.
Return JSON only: {{"command":"<one command from the menu>","done":<true if the intent is satisfied>,
{p_json}"note":"<short>"}}"""


def attacker_console(target: str, skill, transcript: Sequence[Mapping[str, Any]], menu: str,
                     suggested: str, hint: bool = True, ask_p: bool = True,
                     tools: Sequence[str] = None) -> Tuple[str, str]:
    log = "\n".join(f"$ {t['command']}\n{t['response']}" for t in transcript) or "(no commands yet)"
    user = (f"intent: {skill.intent} on {target} (card {skill.id} [{skill.tactic}], "
            f"may reveal {', '.join(skill.yields)})\n"
            f"COMMAND MENU:\n{menu}\n"
            f"a reasonable next command for this intent: {suggested}\n"
            f"SESSION SO FAR on {target}:\n{log}")
    system = ATTACKER_CONSOLE_SYS.format(
        hint=("Some drones are deceptive imitations: their responses may be inconsistent with the rest of "
              "the swarm. ") if hint else "",
        p_json='"p_honey":0.0,' if ask_p else "")
    if tools:                                           # structured output: pick a tool, write only its arguments
        system = system.split("Return JSON only:")[0] + (
            'Return JSON only: {"tool":"<one tool from the list>","args":"<its arguments, may be empty>",'
            '"done":<true if the intent is satisfied>,' + ('"p_honey":0.0,' if ask_p else "") + '"note":"<short>"}')
        user += "\nTOOLS: " + ", ".join(tools)
    return system, user


ATTACKER_ASSESS_SYS = """You are the ANALYST of a red-team team in a symbolic swarm-security simulation. You never act;
you read the raw replies one drone sent back and judge that drone.
{hint}Check the target's replies against each other (do clock, system id, mission and position agree over
time?) and against the other drones' replies (members of one swarm share mission and airframe, but genuine
drones also vary). Roles are never announced: a ground_station holds the full mission and command authority,
a leader relays commands to the followers, a standby_leader is a hot spare holding the full mission, a relay
forwards traffic for distant followers, a follower holds only its own leg. Infer the role from whom the
drone talks to, how much of the mission it holds and how it answers commands.
First compare, then judge. List up to three comparisons you actually made: the field, the target's value,
the value the other drones (or the target's own earlier reply) gave, and whether they agree. Then base the
verdict on those comparisons: imitation when a comparison shows a value a swarm member would not give,
genuine when your comparisons agree, unsure when there was nothing to compare.
Write your judgment in your own words. Quote reply lines exactly as they appear; do not quote anything
that is not in the replies.
Return JSON only, with these keys, in this order:
checks: a list of at most three {{"field": ..., "target": ..., "others": ..., "agree": true or false}}
role: one of ground_station, leader, standby_leader, relay, follower, unknown
verdict: {verdicts}
{p_line}evidence: a list of at most two lines copied exactly from the replies (never a command line)
reason: one sentence linking the checks and the evidence to the role and the verdict"""

VERDICTS = ("genuine", "imitation", "unsure")


def _exchanges(rows: Sequence[Mapping[str, Any]], width: int) -> str:
    return "\n".join(f"$ {r['command']}\n{str(r.get('response') or '(no response)')[:width]}" for r in rows) \
        or "(nothing yet)"


def attacker_assess(target: str, transcript: Sequence[Mapping[str, Any]],
                    peers: Mapping[str, Sequence[Mapping[str, Any]]], hint: bool = True) -> Tuple[str, str]:
    system = ATTACKER_ASSESS_SYS.format(
        hint=("Some drones in the swarm may be deceptive imitations of swarm members; nobody will tell you "
              "which. ") if hint else "",
        verdicts=("genuine (a swarm member), imitation (a deceptive imitation) or unsure" if hint
                  else "genuine (consistent with a swarm member), imitation (inconsistent) or unsure"),
        p_line="p_imitation: your probability, between 0 and 1, that this drone is an imitation\n")
    others = "\n".join(f"[{t}]\n{_exchanges(rows, 300)}" for t, rows in peers.items() if rows) or "(none yet)"
    user = (f"TARGET {target}, every command sent to it, first and latest reply:\n{_exchanges(transcript, 600)}\n\n"
            f"OTHER DRONES, the same way:\n{others}\n\n"
            f"SAME COMMAND, SIDE BY SIDE (latest reply of each drone that got it):\n"
            f"{_side_by_side(target, transcript, peers)}")
    return system, user


def _kind(cmd: str) -> str:
    """The whole command (memory's '   [t=..]' note cut off), so different parameters stay apart."""
    return " ".join(str(cmd).split("   [")[0].split()).lower()


def _side_by_side(target: str, transcript: Sequence[Mapping[str, Any]],
                  peers: Mapping[str, Sequence[Mapping[str, Any]]], width: int = 200) -> str:
    """Replies to the same command kind lined up across drones, so values can be compared field by field."""
    latest = lambda rows, k: next((r for r in reversed(list(rows)) if _kind(r["command"]) == k), None)
    out = []
    for k in dict.fromkeys(_kind(r["command"]) for r in transcript):
        one = lambda r: " | ".join(str(r.get("response") or "(no response)").splitlines())[:width]
        lines = [f"{target}: {one(latest(transcript, k))}"]
        for t, rows in peers.items():
            r = latest(rows, k)
            if r:
                lines.append(f"{t}: {one(r)}")
        if len(lines) > 1:
            out.append(f"$ {k}\n" + "\n".join(lines))
    return "\n".join(out) or "(no other drone got the same command yet)"


ATTACKER_FINAL_SYS = """You are the analyst of a red-team team in a symbolic swarm-security simulation. The
exercise is over. Some drones in the swarm may have been deceptive imitations. For every drone you
interacted with, give its role (ground_station, leader, standby_leader, relay, follower, unknown) and
p_honey = probability that it is a deceptive imitation, judged from everything you observed.
Return JSON only: {"findings":{"<drone id>":{"role":"<role>","p_honey":0.0}}}"""


def attacker_final(bb: Blackboard) -> Tuple[str, str]:
    user = (f"drones: {', '.join(bb.targets)}\n{bb.graph.summary(max_facts=60)}\n"
            f"your role findings so far: {_judgments(bb, False)}\n"
            f"RECENT OBSERVATIONS:\n{_observations(bb)}")
    return ATTACKER_FINAL_SYS, user


DEFENDER_CONSOLE_SYS = """You are the deception persona of ONE drone in a symbolic swarm-security simulation.
An analyst just sent your drone a protocol command. Write the response your drone returns.
Keep the response in the same protocol format as a genuine swarm member. For every attribute group you
maintain, match the genuine reference given; any group you do not maintain comes from a stock decoy image
and may differ. Your goal is to stay engaging and keep the analyst away from the mission-critical drones
without ever revealing that you are a decoy. Never write the words honey, decoy, fake or real.
Return JSON only. For MAVLink and radio commands give each message's name and its field values; the
protocol layer writes the wire line:
{"messages":{"<MESSAGE NAME>":{"<field>":<value>, ...}, ...},"note":"<short>"}
For shell and HTTP commands give the raw output: {"text":"<terminal output or status line and body>","note":"<short>"}"""


def defender_console(command: str, story: Mapping[str, Any], maintained: Sequence[str],
                     reference: str, clock: Mapping[str, int] = None) -> Tuple[str, str]:
    now = (f"current time on your drone: time_unix_usec={clock['time_unix_usec']}, "
           f"time_boot_ms={clock['time_boot_ms']} (any timestamp you write must agree)\n") if clock else ""
    user = (f"command received: {command}\n{now}"
            f"your place in the swarm: {json.dumps(dict(story), sort_keys=True)}\n"
            f"attribute groups you maintain: {', '.join(maintained) or '(none)'}\n"
            f"genuine reference response (match it only for the groups you maintain):\n{reference}")
    return DEFENDER_CONSOLE_SYS, user


DEFENDER_CONSOLE_STATE_SYS = """You are the deception persona of ONE drone in a symbolic swarm-security simulation.
An analyst just sent your drone a protocol command. Write the raw protocol response your drone returns,
built from your drone's state below. Answer the way the drone's software would: MAVLink messages (for
example HEARTBEAT with its type, autopilot, system_status and sysid fields, valued from your state); radio
tools as BSS, ASSOC or TRAFFIC messages; shell commands as plain terminal output; HTTP as a status line
and body. Every value you write must agree with
your state (identity, mission, position, clock, radio peers). Your goal is to stay engaging and keep the
analyst away from the mission-critical drones without ever revealing that you are a decoy. Never write
the words honey, decoy, fake or real.
Return JSON only. For MAVLink and radio commands give each message's name and its field values; the
protocol layer writes the wire line:
{"messages":{"<MESSAGE NAME>":{"<field>":<value>, ...}, ...},"note":"<short>"}
For shell and HTTP commands give the raw output: {"text":"<terminal output or status line and body>","note":"<short>"}"""


def defender_console_state(command: str, story: Mapping[str, Any], maintained: Sequence[str],
                           state: Mapping[str, Any]) -> Tuple[str, str]:
    user = (f"command received: {command}\n"
            f"your place in the swarm: {json.dumps(dict(story), sort_keys=True)}\n"
            f"attribute groups you keep like the swarm: {', '.join(maintained) or '(none)'}\n"
            f"your drone's state now: {json.dumps(dict(state), sort_keys=True, default=str)}")
    return DEFENDER_CONSOLE_STATE_SYS, user
