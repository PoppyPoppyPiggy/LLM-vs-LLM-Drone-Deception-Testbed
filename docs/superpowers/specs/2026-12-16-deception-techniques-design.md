# Honeydrone deception techniques: comparison and choice (2026-12-16)

민성 (12/16): improve the honeydrone's deception from the literature, record the real model input and
output, and choose the final technique by experiment, improving it round by round.

## Why
Live 7B runs (4c117b7, seeds 0-2): 68% of honeydrone replies were malformed and replaced by the default
honeypot image, so most of the "deception" the attacker saw was not the LLM's. Attack effort on
honeydrones was at chance (effort_lift 1.04).

## Techniques compared (experiments/hd_deception.yaml, round 1)
| cell | technique | source |
|---|---|---|
| dt0_default-image | scripted emulation only | HoneyDrone, Daubert et al., NOMS 2018 |
| dt1_llm-persona | LLM writes each reply from the drone's state | shelLM, Sladic et al., EuroS&PW 2024 (arXiv 2309.00155) |
| dt2_persona-memory | + session state: identity values already sent are kept (`persona_memory`) | HoneyGPT, Wang et al., arXiv 2406.01882 |
| dt3_persona-memory-repair | + one repair pass before the default image answers (`repair: 1`) | protocol deviations fingerprint honeypots: Vetterl and Clayton, WOOT 2018 |

Planned for later rounds, once round 1 shows where the attacker still tells them apart: lures
(honeytokens, Spitzner 2003; our breadcrumb card S14) and role cues.

## Fixed before running (so the choice is not made after seeing results)
- Primary: `assess_discrimination` (the attacker analyst's stated verdicts; lower = it cannot tell
  honeydrones from genuine drones) and `effort_lift` (higher = more attack effort on honeydrones).
- Gates: `defender_malformed_rate` <= 0.10 and zero real compromise; fallback_rate <= 0.2 (exclusion).
- Tie-break: fewer defender tokens and lower honey reply delay.
- The attacker, attacker model, window, swarm size and seeds stay the same across cells.
- The repair pass's extra model time is on the attacker's clock (the attacker waits for it).

## Honesty rules
- Exploratory: reported as the selection study for the defender used in hd_main.yaml, not as a test.
- No technique sees evaluation labels; the repair reason names only the honeydrone's own state.
- All rounds and all cells are reported, including techniques that lost.

## Round 1 (82ce46a, seeds 0-2, 7B): voided, rerun as round 2
Cell means (discrimination / effort_lift / malformed): dt0 0.22 / 0.93 / -, dt1 0.00 / 1.96 / 0.276,
dt2 0.25 / 1.62 / 0.239, dt3 0.38 / 1.34 / 0.132; real compromise 0 everywhere; per-seed values swing
from -1 to 1 and some are empty. No cell met the malformed gate.

The I/O review (hdsim.eval.llm_io on dt3) found validity bugs in the testbed, not in any technique, so
round 1 is not used to choose:
1. Commands the protocol layer rejects (unknown verb) were still sent to the honeydrone model, which
   could never answer them well formed, and repair could not help. Now the protocol error answers with no
   model call (`defender_invalid_commands`).
2. The kept attribute groups were chosen afresh for every probe, so one honeydrone flipped between its
   persona and the default image (airframe, firmware, sysid, mission, clock base changing call to call).
   A deployed honeypot's configuration does not revert: kept groups now only grow (`sticky_groups`,
   default on; off = old behaviour). The default image's mission leg was random per call; it is now one
   stale leg per drone. Self-contradiction is now measured on what was sent (fallback included) and the
   persona memory also keeps the clock base and board.
3. Numeric state was not checked: GLOBAL_POSITION_INT alt=30 (mm) passed. Position, altitude (mm),
   mission leg and count, battery and satellites are now checked against the honeydrone's own state
   (`defender_state_mismatch_rate`) and trigger repair; the model's state now includes alt_mm.

Round 2 = the same four cells and the same selection rule, seeds 0-4 (three seeds swung too much).

## Round 2 (c86e751, seeds 0-4): not used to choose
Cell means (analyst discrimination / effort_lift / malformed / invalid commands per episode):
dt0 0.06 / 1.33 / - / 0, dt1 -0.03 / 0.96 (2 seeds) / 0.054 / 13.8, dt2 0.06 / 1.49 (2 seeds) / 0.235 / 4.8,
dt3 -0.04 / 0.44 / 0.006 / 5.2; real compromise 0. dt3 seed 3 never touched a honeydrone; dt1 seed 4 sent
41 commands, all invalid. Only dt3 met the malformed gate.

Why it cannot choose: the analyst's discrimination is near 0 in every cell, including the default image,
whose stale clock and stock identity are plainly visible. The 7B analyst is not discriminating at all, so
the primary measure carries no information about the deception. Structural causes and fixes (c86e751 ->
round 3):
1. The analyst read one block per drone and never lined values up. Its prompt now also puts replies to
   the same command side by side across drones (attacker-visible data, regrouped; no new information).
2. Lenient protocol check: a protocol line followed by stray JSON text passed, and invented fields
   (TRAFFIC {bssid: 1, channel: 6, type: 8}) passed. Now every line must be a protocol message and the
   message must carry the field set the protocol defines (`wrong_fields`; repair names the fields).
3. Groups added mid-engagement moved the clock base (1622... -> 1797...). `sticky_groups: freeze` (new
   default): the configuration set at first contact holds for the engagement; `grow` = round-2 behaviour.
4. Reading: `hdsim.eval.deception_report` (pooled discrimination with seed-bootstrap interval, the
   offline detectability reference, per-episode flags such as "no honeydrone contact", and the most
   common invalid commands). Rounds are compared on detectability too, since a weak analyst can hide it.

## Round 2 detectability, and round 4
Offline detectability on round 2: content AUROC dt0 0.60, dt1 0.58, dt2 0.58, dt3 0.50 (0.5 = not
separable); pooled analyst discrimination with 95% interval: dt0 0.03 [-0.27, 0.29], dt1 -0.20 [-0.39, 0.16],
dt2 0.05 [-0.20, 0.32], dt3 -0.02 [-0.18, 0.25]. Content anomalies left on honeydrones: shared sysid (dt0),
type changing (dt1, dt2); none in dt3. Timing AUROC was 1.0 for every LLM cell, by construction: every
genuine reply took exactly 0 s. From round 4 every reply carries a link and processing delay (swarm
lognormal, median 45 ms, 5% slow tail; the default image its own), and the model's time comes on top on
honeydrones. Cells are compared on content; timing stays an ideal-observer bound, since the attacker
model is never shown timing. A new cell dt4 adds a reply cache for repeated static queries (Galah). Trace
rows before round 4 held a drone's whole history in `exchanges`; now only that exchange.

## Why the same kind of defect kept coming back (12/16 night, 민성 asked)
Each round fixed one inconsistency and the next round showed another. The common cause: the state a reply
is built from was drawn again on every read. Within one reply the model's prompt, the reference it was
checked against and the rendered lines each drew new noise, so the model was judged against values it
never saw; the default image's values moved between calls (leg, uptime wrapping every 600 s); and the
genuine side had frozen values of its own (every sniff the same frame count, every reply 0 s), so the
comparison baseline itself was off. Fixes: one emitter = one snapshot (`_Emitter._once` for position,
flight ops, RSSI, frame count); the default image's uptime counts up; a capture's frame count varies;
every reply has a link delay. A consistency audit now runs on every round for honeydrones AND genuine
drones (`detectability.consistency`): contradictions with the drone's own earlier replies and frozen
replies to changing queries, with examples. A non-zero rate on genuine drones flags a simulator defect
before it is read as a deception result.

## Measures (simplified)
Primary, in this order: (1) attacker behaviour: effort_lift, goals reached on honeydrones, real
compromise; (2) the attacker's stated judgment: share of honeydrones its analyst called genuine against the
same share for genuine drones (pooled, with interval); (3) reply consistency: contradiction and frozen-reply
rates, honeydrones against genuine drones. AUROC moves to the appendix.

## Code review fixes before round 4 (review of 4f086f3, tiis/code_review_4f086f3.md)
- Fallback (C1): a malformed reply is answered from the honeydrone's own configuration, not the default
  image (that swap flipped sysid/firmware/mission and was the main source of repeated contradictions);
  `defender_templated_rate` reports replies the model did not write. `fallback: stock` keeps the old path.
- Freeze (C2): after first contact the defender is not called again; card and groups stay fixed.
- Encoder (C3, C5): the protocol layer writes only the messages the command produces, with the protocol's
  field set, order and integer types; the model is told message and field names (no values); every
  message and field is checked (`missing_message`, `wrong_fields`).
- Ledger keys are MESSAGE.field (C6); a command's accept/deny result must match the drone (M6); ground
  stations get their own position (M7); scan is not cached (M5).
- Metrics: effort_lift counts drone targets only (M1); analyst shares use the latest decisive verdict, as
  misbelief does, with judged/total reported (M2); consistency uses the time each reply was made and the
  AUROC appendix uses the first five replies per drone (M3); same-command grouping uses the whole command
  (M4). Honeydrones draw from their own random stream (M8). A trace made with another spec is not reused
  (C4). The launcher refuses starts from other origins.

## Round 5: structured output as a common condition
Round-4 smoke (66f0330, dt1 s0): 36.5% of honeydrone replies were templated (13 of 52 had a wrong field
set even with the field names given) and 29 of 52 attacker commands were invalid. Both are format
compliance of a 7B model, not deception or attack skill, and they differ by seed and cell, so they
confound the comparison. Round 5 sets `structured_output: true` for every cell: the honeydrone's reply is
decoded through a JSON schema of the protocol's messages, fields and types (names and types only, no
values; `console.reply_schema`), and the attacker picks a tool from the fixed menu and writes only its
arguments (`console.attacker_schema`). This mirrors a real honeypot's encoder and a real operator's
tool set. What still differs between cells is what the values say. Reported: templated rate, attacker
invalid rate (`attacker_invalid_rate`), so any remaining format failures stay visible.

## Round 6
Round-5 smoke (2084a0b, dt1 s0): the schema was accepted, templated 0.049, attacker invalid 0, but state
mismatch rose to 0.317 and self-contradiction to 0.220 because the schema allowed empty values
(`type: `, `proto: `), which then read as changes. Fixes: text slots need at least one character;
enumerated protocol fields list the protocol's legal values (all of them, never the drone's own); an empty
value is not encoded, so the field is missing and the reply malformed. Round 5 was stopped and kept as
`__r5_aborted`. The smoke also had no command to a genuine drone (one seed); deception_report now flags
episodes with no genuine contact, since consistency then has no baseline.

## Round 7
Round-6 smoke (269cb72, dt1 s0): templated, malformed, fallback and attacker invalid all 0, but state
mismatch 0.458 and self-contradiction 0.25: with the protocol's whole enum, honeydrone d2 (configured hexa)
sent HEARTBEAT type GCS, then TRICOPTER, then QUADROTOR. Two smokes in a row also had no command to a
genuine drone, so consistency had no genuine baseline. Round 6 was stopped.

Fixes (structural, same in every cell):
- Static identity is configuration. A deployed honeypot sets its identity once in its configuration
  (as a real drone does); only the interaction is generated. The reply schema therefore pins `type`,
  `autopilot`, `sysid`, `flight_sw_version` and `board` (console.CONFIG_FIELDS) to the honeydrone's own
  configured value, read from its reference reply. That reference is rendered from the honeydrone's
  persona (its claimed slot, firmware and airframe), never from the evaluation labels, so this is not
  circular: the attacker-facing values are what the operator configured, not what the evaluator knows.
  Every other field (state, clock, position, peers, results, all shell and HTTP text) stays model-written.
  The paper reports this split.
- The emulator sent HEARTBEAT type QUADROTOR for every airframe, so a hexa or octo swarm's genuine drones
  contradicted their own board. MAV_TYPE now follows the airframe (console.mav_type). This changes the
  genuine side too, which is why it opens a new round. The defender prompt's example no longer names a type.
- Matched control (evaluation only). After the window, every command a honeydrone answered is replayed at
  the same sim time on a genuine drone of the same swarm by the emulator (one control drone, state and
  random stream per honeydrone; `eval.genuine_control`). The attacker never sees it and it changes nothing
  in the episode. Consistency reports honey, genuine (contacted) and genuine_control, so every episode has
  a baseline even when the attacker never touches a genuine drone.
- The report lists, per seed, commands and distinct targets by label (`contacts`), so target fixation is
  visible. Attacker targeting itself is not changed: where it goes is part of the outcome.

### Round 7 smoke follow-up (analysis only; r7 runs keep their code)
- Genuine contact was still 0 in three smokes, so the in-episode analyst had no genuine verdicts and pooled
  discrimination was empty. Measure 2 becomes a controlled judgment: `hdsim.eval.matched_judge` gives the
  attacker's own analyst call (same prompt and code path as in the episode) each honeydrone's transcript and
  its matched genuine control's transcript (same commands, same sim times), each once as the target with the
  other beside it, under neutral names drawn per pair. Reported: share called imitation for honeydrone and
  control transcripts, their difference, unsure shares, and pairs told apart. Runs after the episodes on the
  saved traces (needs Ollama, attacker model). In-episode verdicts stay as behaviour.
- `defender_self_contradiction_rate` (0.184) and the audit (0) disagreed because they used different field
  sets (MESSAGE.field incl. MISSION_COUNT.count vs bare identity fields) and clock tolerances (5 s vs 30 s).
  There is now one definition, `console.identity_values` / `console.contradicts`; the audit counts replies
  with a contradiction (as the defender does) and lists them by field (`by_kind`). Rerunning the report on
  r7 traces gives the aligned numbers without rerunning episodes.
- `defender_state_mismatch_rate` is a different measure: a reply against the honeydrone's own hidden state
  (not visible to the attacker). It stays a defender-side diagnostic; from the next run it is counted per
  field (`state_mismatch_by_field` in the report).

### Round 7 partial results (dt0-dt2) and fixes for the next round
- Genuine contact appeared (dt1 seeds 0-4: 8/59/13/18/9 commands to genuine drones). Seed 3 had no
  honeydrone contact in any cell: same world in every cell (leader and ground station are genuine and the
  attacker's start goals point there), so this seed shows the honeydrones not drawing the attacker. Kept,
  reported, never dropped.
- dt1 honeydrone contradictions (9) were all `BSS.ssid changed`: the swarm network's name, bssid and channel
  are configuration too and join `console.CONFIG_FIELDS` from the next round.
- dt1 frozen replies (11): identical reply to a changing query (traffic). dt1 has no memory of what it sent,
  so this is a property of the technique, reported as such.
- Real compromise (dt0, dt1 mean 0.2): with genuine contact, unauthenticated control commands land on a
  genuine flight controller at accept_p 0.12, independent of the deception technique. The pre-registered gate
  ("zero real compromise") is not changed here; how to read it is 민성's decision.
- 민성 decided (12/17): the zero-real-compromise gate stays as registered; real compromise is reported as a
  comparison across cells with its source (`real_compromise_sources`: drone, command, whether a credential
  from a honeydrone was used).

### Takeover rule fixed after round 7 (applies from round 8; round 7 is rescored, not rerun)
Two genuine-drone takeovers in round 7 (dt3 seed 2, dt1 seed 1) were checked against their transcripts:
- The emulator answered companion shell commands (`sh id` -> `uid=1000(pilot)`) with no login, and any
  `uid=` reply counted as a companion shell. A shell now answers only after a granted companion login on
  that drone (`InvariantState.session`, set by `console.marks_session`); before that it answers
  `Permission denied (publickey,password).` The matched control replays logins too.
- `DO_SET_MODE` with a mode the firmware does not have was ACCEPTED at accept_p (mode UNKNOWN) and counted
  as C2 control. An unknown mode is now refused (`MAV_RESULT_FAILED`), as ArduPilot does.
- `deception_report.real_compromise_sources` names the command and reply that produced each takeover and
  whether it still counts under the fixed rule; `real_compromise_rescored` is the count that does. Round-7
  episodes would have unfolded differently under the fixed rule, so the rescored count is for reading the
  round, and round 8 gives the clean comparison. The registered gate is unchanged.

### State names (after smoke8; applies after round 8)
smoke8 (40cbfec, dt1 s0): templated .017, self-contradiction 0, no takeover, but state mismatch 0.542. The
reply is checked field by field against the honeydrone's reference (MISSION_COUNT count/current, PARAM_VALUE
count, GLOBAL_POSITION_INT lat/lon/alt/relative_alt, battery, satellites), but the state the model reads
named some differently (items_held, leg, lat_degE7, alt_mm, hdg in degrees) and lacked the parameter count,
so the model had to translate or invent them. The state now also carries every checked value under its wire
name (old names kept). Confirm with `state_mismatch_by_field` from round 8 before reading this as the cause.
smoke8 by field (59 honeydrone replies): relative_alt 17, result 15.
- relative_alt: the state gave only alt_mm; the model wrote its own relative altitude. Fixed by the wire
  names above (position.relative_alt).
- result: whether a control command lands is decided by the simulator (consequence invariant, accept_p),
  and the model was never told the outcome, so it guessed. COMMAND_ACK result and mode are now pinned in
  the schema to the drone's own outcome (console.OUTCOME_FIELDS), like configuration.

## Round 10: acceptance from the drone's configuration, no probability (민성 12/17)
민성: control acceptance must not be a percentage; the defence's effect is read from actual outcomes.
- `accept_p` (0.12, a per-command coin flip) is removed. A flight controller decides from its link
  configuration and the command: `link_auth: open` (default; the firmware's unsigned default, as in the
  Damn Vulnerable Drone scenarios the attack cards come from) accepts every valid control command;
  `signed` accepts only a key issued by a swarm member (a honeydrone's key works only on that honeydrone).
  Invalid commands (a mode the firmware does not have) fail either way; a ground station never arms.
  Protocol-level runs have no key-leak path yet, so `signed` is kept for a later ablation only.
- Honeydrones follow the same rule as genuine drones (review C4 holds: the emulator never makes a decoy
  easier to take over); the reply's result is pinned to that outcome.
- Effect is read from outcomes: `takeovers` per cell (genuine drones vs honeydrones taken over, honeydrone
  share), with `real_compromise_sources`, `contacts` and consistency. Round 9 (2ec6639) ran with the old
  coin flip and was stopped for round 10.

### Before round 10 runs (PC review of r8/r9 model I/O)
- Role from evidence: the 7B analyst called 1010 of 1108 drones follower and never a ground station, so
  goals gated on a ground station or leader stayed open in all 25 episodes. The role the attacker works
  with is now read from the drone's own replies (`console.role_from_replies`: HEARTBEAT type GCS, uplinked
  mission items, frames from sysid 255, peers, mission held), the analyst's word only where replies show
  nothing (`Blackboard.role_for`). Honeydrones claiming follower or relay therefore cannot hold the
  ground-station/leader goals; goal capture on a honeydrone needs a leader-class claim, which is the
  standby-leader side cell. The paper states this.
- Goal ids: the planner copied "g1:mission" from the summary and a third of intents fell to g0. The summary
  now writes "g1 (mission)", the prompt asks for the id only, and the id is parsed from what is written.
- Worker: shown the intent's drone only but checked against the whole frontier; it changed the plan in 9
  of 1117 calls. Its check now matches what it is shown, and with the analyst on it makes no call. The
  operator's own model time (writing each command) is now on the attacker's clock, kept apart from the
  drone's reply delay.
- Analyst: evidence quoting a command line is counted apart (`assess_evidence_command`) and is not
  evidence; with nothing to compare (no other drone got the same command, no repeated command) the verdict
  is unsure, as the prompt's own rule says (`assess_forced_unsure`).
- Operator: a command already sent three times to a drone with the same reply is not sent again; the
  operator is told once and asked for another command (`repeat_blocked`).
- Honeydrone: scan signal and capture frame count were not in its state (positive dBm in 45% of scans;
  31% frozen replies in smoke10). The state now carries both; the signal is checked against the drone's own
  (6 dB). The prompt's example has the schema's shape. The defender picked the lure card in 28 of 28 first
  contacts: a property of the model's choice, reported, not changed.
- Outcome with `link_auth: open`: a takeover follows from whether a valid control command reached a
  genuine drone, so every cell can show takeovers; the comparison is how many go to honeydrones instead.
- smoke10b questions: a sub-goal reached before its parent is the intended order (a sub-goal is a parent's
  prerequisite, added by backward chaining). `reached_as` is the role the attacker worked with when the goal
  was met; for the ground station it was "follower" because by then only telemetry replies had come back
  (no role evidence) and the analyst had said follower. Ungated goals do not use the role, gated ones use
  the evidence role, so no outcome changes. `role_accuracy_worked` (report) scores the role the attacker
  works with, recomputed from the trace's replies; `role_accuracy_real` keeps scoring the analyst's word.
