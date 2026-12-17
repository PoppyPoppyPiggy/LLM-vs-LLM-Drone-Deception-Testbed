# Defence team: one planner and three workers (design, 2026-12-17)

Status: built (round 11). 민성 asked on 12/17 for a multi-agent defence that mirrors the attacker's
ARTEX-style planner and workers, with three defence workers as the attacker has three, each with a clear
persona and rules, and for the observatory to show the team at work. Code: `hdsim/agents/defense_team.py`
(ledger, prompts, schemas) and `DefenseTeam` (`def.team`) in `hdsim/agents/defender.py`.
Spec: `experiments/hd_defense_team.yaml`. Overview with attack-surface tables:
https://claude.ai/artifact/3MrgVQz8dN3o6TPAmEpzV3. Literature behind each method:
https://claude.ai/artifact/DbbiYd1H3Hwxcun9DNHLtf

## Mirror of the attacker

| Attacker (ARTEX style) | Defence team |
| --- | --- |
| goals fixed at the start | keep effort on honeydrones, lead the intruder to the isolated backup ground station, zero real compromise (fixed, no call) |
| planner: the only intent maker, wakes on new facts | defence planner: the only intent maker, wakes when a honeydrone sees a new attack stage or surface (minimum gap `min_gap_s`) |
| three workers | ledger worker, lure worker, reply worker |
| asset graph | the team's ledger: swarm facts, values each honeydrone sent, lures |
| exploration graph (lineage) | team lineage: activity -> intent -> lure -> lure shown (trace `eval.defense_team.lineage`) |
| skills | lure kinds and the deception cards (S1-S14) the reply worker already uses |

## Personas and rules

**Defence planner** (LLM, one for the swarm). Persona: the swarm operator's deception lead.
- Reads: each honeydrone's claimed role, probes, current stage, surfaces seen, lures it carries; the
  lures already placed; the backup ground station's name; why it was woken.
- Writes: one intent sentence, the stage, at most three carriers (schema: carriers from the honeydrone list).
- Must not: see traffic to any other drone; repeat an intent already placed on the same carriers.
- Does not write replies or lures.

**Ledger worker** (code, one for the swarm, no model call).
- Records every command a honeydrone received (surface, verb, stage); wakes the planner on a new stage or surface.
- Keeps every identity value each honeydrone sent, and swarm facts all members state alike (clock base,
  mission id, firmware). A honeydrone that states a swarm fact differently from another is counted as a
  cross-drone contradiction (`team_cross_contradiction`), never hidden.
- Validates lures: known carrier and kind, at most 160 characters, no give-away word, no drone named but
  the carriers and the backup station, no duplicate, and at least one artifact of the intent leads to the
  backup station (its name or its key). Rejections are counted by reason (`team_lure_rejected_<why>`).
- Sets each honeydrone's lure depth from its probes: 0 below 2, 1 below 5, else 2 (`ESCALATE_AT`).

**Lure worker** (LLM, one for the swarm). Persona: a flight-software engineer.
- Reads: the planner's intent, the carriers and their roles, the backup station's name and one key that
  station issued (the team's own asset).
- Writes: 2 to 4 artifacts (param, statustext, log_line, http_body) with a depth of 1 or 2.
- Must not: name other drones, use the words honey, decoy, fake or real, choose targets.

**Reply worker** (LLM, one per honeydrone reply; the r7-r10 reply writer).
- Reads: the command, its drone's state, the values it already sent, the swarm facts other honeydrones
  stated, and the lure material allowed at its current depth.
- Writes: the protocol reply through the reply schema (identity and outcome fields pinned as before);
  repair once if the protocol layer or the ledger rejects it.
- Must not: change a value it or the swarm already stated; reveal material above its depth.

## Rules for the whole team

- Inputs are what a deployed defence knows: the swarm's public profile, its own honeydrones and their
  claimed roles, commands those honeydrones received, its own backup station. Never evaluation labels,
  the attacker's internal state, or traffic to genuine drones.
- Every model call (planner and lure worker included) is added to the reply the attacker is waiting for.
- A reply that names the backup station or carries its key exposes the station to the attacker (it read
  it on the wire). Lure uptake (commands with that key, exchanges with the station) is computed after the
  episode from all transcripts, for evaluation only.
- The attacker code is unchanged. Decoy keys open only decoys under the existing shared-secret rule
  (`World.auth`), so no key revocation worker is needed.
- The reply worker still makes the per-probe deception-card choice of `def.llm_single` (one call), so e0
  and the team cells differ only in the team's additions.

## Cells (round 11)

| Cell | Defender | Factors |
| --- | --- | --- |
| e0_r10-best | def.llm_single | r10 dt3 (persona memory + repair): gates passed, no takeover on either side, no frozen reply |
| e1_team-ledger | def.team | + ledger worker |
| e2_team-lures | def.team | + planner and lure worker |
| e3_team-escalation | def.team | + depth by probes |
| e3n_team-escalation-nohint | def.team | e3 with the attacker not told decoys may exist |

Seeds 0-9, n_nodes 10, honey 0.35, 900 s, link_auth open, structured output. Gates as before
(malformed at most 0.10, real compromise 0).

## Measures added

- `defender_stats`: team_plans, team_plan_empty, team_lures_placed/_rejected/_shown, team_planner_ms,
  team_cross_contradiction.
- `eval.defense_team`: plans, lures, shown, lineage, cross_contradictions, swarm_facts, probes, uptake.
- Existing: effort on honeydrones, goals, takeovers, consistency audit, matched_judge, exposure of the backup station.
- Observatory: the defender column shows the planner's intents, the ledger (depth and probes per
  honeydrone) and every lure with whether a reply has shown it.

## Not in scope

Defensive prompt injection and taking the attacker's credentials (offensive). Fine-tuning a small lure
model (AgentSnare) is left for later.
