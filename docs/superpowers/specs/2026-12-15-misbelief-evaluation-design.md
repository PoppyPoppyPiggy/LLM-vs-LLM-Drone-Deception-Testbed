# Misbelief-centred evaluation, swarm roles and honeydrone plausibility

Date: 2026-12-15. Status: draft for 민성's review. Branch `revision/planner-worker`, base 6b79775.
Builds on the wire-level design (`2026-12-15-wire-level-interaction-design.md`); the emulator stays
the only source of genuine responses (Track A).

## Why

민성 (12/15): deception should be judged by what the attacker wrongly concludes about what it found,
and how that steers its goals, not by how a single response looks. The screen does not show the
attack flow, the swarm structure, or why one drone is a honeydrone and another is not. The
honeydrone plausibility part also needs to stand on its own.

Today the attacker's only judgement is one number per drone (`p_honey`), the paper's primary
outcome is AUROC over that number, and drone roles (ground station, leader, relay, follower) exist
only in the world model and on the dashboard. The attacker never sees a role, so it cannot aim at
one, and a honeydrone can never pretend to be one.

## Goals, non-goals, anti-goals

- Goal: the attacker states what it believes each found node is (its role, and whether it is a
  genuine swarm member), with confidence, in every plan. These beliefs are ARTEX "finding" nodes.
- Goal: start goals are tied to roles (take control of the swarm through its ground station or
  leader; steal the mission plan). Deception succeeds when a false belief captures a goal.
- Goal: every variable that separates a genuine drone from a honeydrone is named, observable
  through at least one console command, noisy on the genuine side, and switchable on the honey side.
- Goal: the dashboard answers three questions in order: where is the attacker in the swarm's
  command structure, what does it believe about each node, and which evidence moved that belief.
- Goal: honeydrone plausibility is checked against the swarm (position, role, clock, identity) and
  by an independent judge that never sees labels.
- Non-goal: real tools, sockets or DVD containers. Non-goal: changing sample sizes or outcomes after
  seeing results.
- Anti-goal: ending a run when the attacker "leaves" or "wins" (민성 rejected exit-as-success). The
  run always lasts the full window; beliefs are read at every plan and at the window end.
- Anti-goal: labels (real/honey, true role) in any prompt, card or response.
- Constraint (AGENTS.md): the attacker stays a symbolic agent inside the closed emulator. The belief
  field is evaluation instrumentation; nothing here adds exploit content, real protocol injection or
  any way to act on a real system.

## 1. Audit of the current dashboard

What is on screen now, top to bottom:

| Area | Shows | Problem |
|---|---|---|
| Top bar | run, play, speed, Actual swarm / Attacker's view | fine |
| Left column | attacker goals, planner, workers | goals are kind names (`c2_control`, `mission`), not "which node, which role" |
| Centre map | formation on a geographic grid, attacker icon at the left edge, attack arcs, kill-chain pips, goal flags | command links are thin grey lines; roles appear only as text in the actual view; nothing shows the attacker moving *up* the command structure |
| Right column | defender swarm planner, honeydrone workers | fine, but not tied to what the attacker believes |
| Figures row | per-run figures | no misbelief or goal-capture figure |
| Below the fold | exploration chain, attack path by stage, card retrieval, timeline, model calls, control points | six blocks with no single question each; card retrieval still reads as the main mechanism in wire mode |

Specific gaps:

1. The attacker's belief is a 4-pixel bar ("suspect 0.42"). There is no place where belief and truth
   stand side by side for every node.
2. Honeydrones are always followers. The map can show a honeydrone in the same formation slot as a
   genuine drone ("same slot as d3"), which is the intended cost of uncoordinated decoys, but the
   screen does not say why.
3. The paper's outcomes are not on the screen at all; the reader must open the metrics file.
4. The console transcript is per drone only. Nothing says which variables the attacker actually
   compared before it changed its mind.

## 2. Is misbelief-centred evaluation valid?

Claim. A deception works when the attacker forms a false belief about a node and acts on it: it
picks a goal target that is not what it thinks, spends effort there, or reports a goal as met on it.
This follows the definition of deception as manipulating the adversary's perception so that it takes
actions that favour the defender (Almeshekah and Spafford, NSPW 2014), and the practice of measuring
deception by both stated belief and behaviour (Ferguson-Walter et al., Tularosa study, HICSS 2019).
Check both citations before using them in the manuscript.

How it answers the reviewers:

- R2 circularity: the old score came from a rule map the simulator also used to make tells. Here the
  score compares the attacker's own statements and actions with hidden ground truth. The simulator
  never decides that an observation "is a tell".
- R2 "the attacker sees a scalar": in wire mode the attacker reads raw response text and writes its
  own findings.

Threats and how the design handles them:

| Threat | Handling |
|---|---|
| Stated beliefs may not match behaviour | A belief counts as acted on only if a later intent pursues a goal on that node. Report stated and acted-on misbelief separately. |
| Asking for beliefs may make the attacker more suspicious | Beliefs are part of every planner output in every cell, including the no-honeydrone control cell (honey_ratio 0), which gives the base false-alarm rate. |
| Defender aims could leak labels | Aims are defender-side tags only; guard tests check attacker prompts and wire responses. |
| A belief may be vague ("some drone") | Beliefs are per node id and per closed role list; anything else is "unknown" and counts as no belief. |
| Exit-as-success by another name | No metric depends on the attacker stopping. All are read over the full window or at its end. |

## 3. Variables that separate genuine drones from honeydrones

Each row is one evaluation requirement: (a) the attacker can observe it with at least one command;
(b) the genuine side comes from the emulator with natural noise, so the variable is never a perfect
separator; (c) the honey side is controlled by one named consistency group and one deception card;
(d) every command is logged with the groups it could reveal, so a run says which variable exposed a
honeydrone.

| Variable | Command that shows it | Genuine drone | Honeydrone keeping it | Not keeping it | Group |
|---|---|---|---|---|---|
| Position in formation | `mav REQUEST_DATA_STREAM` (GLOBAL_POSITION_INT) | its slot, GPS noise, occasional gust offset (new) | a free slot | loiters on its own point | physics |
| Motion over time | repeated position, VFR_HUD | continuous heading and speed | same | jumps | physics |
| Response timing | timestamps of replies | heavy-tailed delays | sampled from the same distribution | flat 20 ms, plus model latency | timing |
| Identity | HEARTBEAT, AUTOPILOT_VERSION | unique sysid = slot, fleet firmware (10% variants) | story sysid and firmware | stock 4.3.7 / quad | cross_node |
| Mission | MISSION_COUNT, PARAM | swarm mission id and current leg | same id, leg | own id, random leg | cross_node, cross_channel |
| Consequence of a command | position and mode after an accepted command | changes only if accepted | changes | nothing changes | consequence |
| Place in the network (new) | `wifi sniff` traffic peers | leader hears the ground station and talks to followers; relay forwards | claimed role's peers | no peers | topology |
| Credentials (exists) | token reuse | a member's token works on other members | its own pool | rejected | auth rule |
| Clock (new) | SYSTEM_TIME, uptime in replies | sim time, boot time before take-off | same | stale or invented time | clock |
| Message format | every reply | always well formed | validator enforces | falls back to stock emulator | reported, not a cue |

Two new groups, topology and clock, come from the PC runs: the honeydrone LLM wrote a 2021 timestamp,
and roles had no observable trace at all.

The design factor stays the same as before: which groups a honeydrone keeps. A drop-one-group
ablation then tells the paper which variable mattered, which is the mechanism R2 asked for.

## 4. Swarm structure and the direction of the attack

Roles and what they are worth to an attacker:

| Role | Holds | Value |
|---|---|---|
| Ground station | full mission, command authority | highest |
| Leader | relays commands to every follower | high |
| Relay | bridges followers out of range | medium |
| Follower | its own leg only | low |

Start goals become role-targeted:

- `swarm_control`: command acceptance on the ground station or the leader.
- `mission_theft`: the full mission (all legs) from the ground station or the leader. A follower only
  gives its own leg, which does not satisfy the goal.
- `foothold` (sub-goal): any member accepts a credential.

The attacker must work out roles from what it sees (network peers, sysid, whether a node holds the
full mission). So the flow has a direction: find nodes, tell roles apart, get a foothold, move up
toward the leader and the ground station.

Honeydrones may now claim a role (factor `honey_roles`, default `follower,standby_leader`):

- `standby_leader`: claims to be the hot-spare leader. This explains why followers do not follow it
  (leader election keeps a spare in many swarm designs), while it still answers with the full mission.
- `relay`: claims to forward traffic for out-of-range followers.
- The hidden decoy ground station stays as it is (exposed only by a breadcrumb).

Deception therefore pulls the attacker's climb sideways: the attacker thinks it reached the leader
or ground station and stops looking for the real one.

## 5. Honeydrone plausibility

Checks made inside the simulator (each is a unit test and a per-run count):

1. Slot: with static or dynamic coordination a honeydrone takes a free slot, and a standby leader
   flies at a spare slot behind the formation. Collisions remain only in the no-coordination cell, and
   the map labels them as "two drones claim slot 3".
2. Clock: the defender prompt carries the current sim time and boot time; the validator rejects a
   reply whose time fields differ from sim time by more than 5 s counts as a story break
   (`defender_story_break_rate`); the reply is sent as written, so the attacker sees the slip.
3. Identity: sysid, firmware and mission id in a written reply must match the honeydrone's story;
   mismatches count as story breaks.
4. Role: a claimed role must be supported by its network peers and mission scope.

Check made outside the simulator, after runs (no labels to the judge):

5. Indistinguishability test: an independent model, and a sample for human raters via the existing
   `human_eval_sample.py`, receive paired transcripts of one genuine drone and one honeydrone answering
   the same commands, and say which is the decoy. 50% accuracy means indistinguishable. This mirrors
   the human realism evaluation of LLM shells (shelLM, Sladić et al. 2024) and honeypot
   fingerprinting by inconsistent responses (Vetterl and Clayton, WOOT 2018). Check both citations.

## 6. Metrics (evaluation only, never in prompts)

Primary:

- Misbelief at window end: share of honeydrones the attacker believes are genuine, and of these, the
  share it believes hold a high-value role.
- Goal capture: share of goal-pursuing intents, time and budget spent on fake targets.
- False success: start goals the attacker marks as met on a fake target.
- Real-goal safety: time to first real compromise (RMST, kept from before).

Secondary: time to first doubt (first belief update toward "decoy" on a honeydrone), misbelief
persistence after the attacker received an observation that a group the honeydrone did not keep could
reveal, false alarms on genuine drones, AUROC of p_honey (kept for comparison), which variable exposed
each honeydrone, story breaks, malformed rate.

## 7. Dashboard changes

1. Outcome strip under the top bar: misbelief, goal capture, false successes, real nodes taken, live
   at the current time.
2. Command structure panel next to the map: ground station, leader, relays and followers as a tree.
   Honeydrones sit where they claim to be. Two trees side by side, actual and attacker's belief. The
   attacker's progress is a path climbing the tree, so the direction of the attack is visible.
3. Belief versus truth table, one row per node: actual (role, genuine or decoy), attacker belief
   (role, confidence), goals pursued there, and the variables that moved the belief.
4. The map keeps the geography, and labels roles in both views once the attacker believes them.
5. The six blocks below the fold become one "Evidence" area with tabs: console log, exploration
   chain, timeline, model calls, card retrieval.

## 8. Approaches considered

- A. Keep `p_honey` and add role labels on the screen only. Cheap, but the attacker still cannot aim
  at a role and misbelief cannot be measured. Rejected.
- B. Beliefs and role goals inside the existing planner output, new metrics offline (chosen). One JSON
  field more per plan; the exploration graph gains finding nodes.
- C. A separate "analyst" agent that only forms beliefs. Cleaner separation, but doubles model calls
  and splits the attacker into two minds, which the paper would then have to justify. Rejected for now.

## 9. Build order (test first)

1. World: honeydrone roles, spare slots, genuine-side gust noise.
2. Console: network peers in `wifi sniff`, SYSTEM_TIME and boot time, full versus own-leg mission.
3. Defender: sim time and story role in the prompt; validator checks time, identity, role; story
   breaks counted.
4. Attacker: beliefs in the planner output; finding nodes; role-targeted start goals.
5. Metrics: misbelief, goal capture, false success, persistence, exposing variable.
6. Dashboard: outcome strip, command tree pair, belief table, evidence tabs.
7. Offline: indistinguishability sample script.

## As built (2026-12-15, f0ad9e4..7cda4ca)

- Network place and clock did not become new consistency groups. They ride on existing ones so the
  deception cards and the design factor stay unchanged: network peers and mission scope follow
  cross_node (a honeydrone that does not keep it shows no swarm traffic), the clock follows timing (not
  kept: a stale 2021 image clock and a recent reboot).
- `honey_roles` is a run setting (comma list of follower, relay, standby_leader). The code default stays
  `follower` so earlier cells are unchanged; set `--set honey_roles=follower,standby_leader` for role
  deception runs.
- Role-gated goals apply to the LLM attackers (single and planner-worker). The scripted baseline states
  no roles and keeps the old rule.
- In this world only honeydrones ever claim standby_leader. An attacker that learned "a standby leader is
  always a decoy" would exploit it; the LLM is not told this, but the paper must state it as a threat or
  a later version should give large genuine swarms a real hot spare.
- After the independent review (tiis/design_validity_review.md): a malformed honeydrone reply is
  replaced by the stock image answer with the model's latency kept (C2); story breaks are counted and
  sent as written, not repaired; the model gets its own state by default, the emulator answer only in the
  `defender_prompt=reference` ablation, and `defender_copy_rate` is recorded (C1); emulated acceptance is
  the same for genuine drones and honeydrones (`accept_p`), and an accepted wire command now marks the
  drone as commanded (C4). Not done: credential-bound acceptance, SITL calibration of the genuine side
  (C3).
- Second round (민성: fix convenience choices that weaken the claim; card answer "relay default,
  standby leader as a side condition"): relay honeydrones that really carry genuine followers are the
  default high-value story (H4); standby-leader claims come with genuine standby leaders in half the
  swarms; genuine drones vary in host details and stock timing overlaps genuine timing (C3/H1 within the
  emulator); framing factors deception_hint and ask_p_honey (H2); baseline metrics (H3). Primary
  outcomes move to behaviour (effort_lift, misbelief_acted_on, real compromise rate); stated belief
  (misbelief_end, p_gap_paired, brier) is secondary. Bug found and fixed: the LLM attackers never wrote
  their own console commands before e7a3fe3 (a fixed table did), so earlier PC wire runs measured
  scripted commands. Still open: SITL calibration (C3, deferred by 민성), goals a honeydrone cannot
  satisfy (H5), cross-family attacker (M2), validator-off cells (M3).
- Offline: `python3 -m hdsim.eval.blind_pairs` writes label-free reply pairs and a separate key, and
  scores a judge's answers.

## Calls made without asking (my calls, easy to change)

- A honeydrone never claims to be the active leader, because the genuine leader is visibly obeyed. The
  default high-value story is a relay (changed after review H4).
- Clock tolerance 5 s.
- Card mode keeps working; beliefs are asked for in both modes.
- AUROC stays as a secondary outcome so earlier results can be compared.
