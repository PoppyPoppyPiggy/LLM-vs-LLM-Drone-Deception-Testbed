# hdsim: graph-based LLM-vs-LLM honeydrone testbed

A discrete-event, symbolic testbed for the TIIS revision. An LLM attacker plans over a fact/goal
graph with 42 abstract attack skill cards (names and one-line intents from the Damn Vulnerable
Drone attack-scenario list) against a small drone swarm in which some drones are LLM-defended
honeydrones. Nothing here talks to a drone, a network or a real tool: skills are cards, outcomes
come from hidden, seeded world profiles.

Design sources: `docs/revision/attack_deception_skills.md` (cards, flows, deception skills,
invariants, time model, fact/goal graph), `docs/superpowers/specs/2026-12-15-planner-worker-swarm-design.md`,
and the comparison design doc (D0–D9, A0–A2, H1–H6).

## Terminology: testbed names and the terms the paper uses

Config keys, metric keys and trace fields keep their short code names so old traces still load. The
dashboard, the paper and these docs use the established term on the right. Check every source
before citing it in the manuscript.

| Code name | Term in the paper and on the dashboard | Where the term comes from |
|---|---|---|
| `io: wire` (alias `io: protocol`) | protocol-level interaction: attacker and honeydrone exchange MAVLink, shell and HTTP messages; the honeydrone is a medium-interaction honeypot whose replies an LLM writes | honeypot interaction levels (Spitzner, *Honeypots: Tracking Hackers*, 2002); LLM honeypots (SoK, arXiv 2510.25939; shelLM, Sladić et al. 2024) |
| `io: card` (alias `io: abstract`) | action-level (abstract) interaction: an action returns a fact, no message text | abstract action spaces in cyber-range simulators (e.g. CybORG, NASim) |
| attack card | attack technique (tactic, technique) | MITRE ATT&CK for ICS; scenario names from Damn Vulnerable Drone |
| deception card / skill S1–S14 | deception technique | MITRE Engage activities (e.g. Lures, Decoy Artifacts, Persona Creation) |
| card retrieval | technique retrieval (BM25) | retrieval-augmented planning |
| story, story break | honeydrone persona; persona inconsistency (a reply that contradicts the drone's own clock, system ID, mission or firmware) | honeypot fingerprinting by inconsistency (Vetterl and Clayton, WOOT 2018) |
| stock image / stock reply | default (unconfigured) honeypot image and its reply | out-of-the-box honeypot images are fingerprintable (Vetterl and Clayton 2018) |
| breadcrumb (S14) | lure: a reply that points to a decoy asset (honeytoken trail) | MITRE Engage Lures; honeytokens (Spitzner 2003) |
| `decoy_gcs` | decoy ground control station | GCS as the C2 node in UAS operations; decoy assets (Engage) |
| fake goal / fake target | decoy objective; decoy asset | Engage goal "Affect" (divert adversary effort) |
| goal capture | effort diverted to decoys | deception metrics of attacker effort and dwell time (Ferguson-Walter et al., Tularosa, HICSS 2019) |
| misbelief, `misbelief_*` | attacker misattribution: a honeydrone the attacker states is genuine (stated belief), and actions taken on that belief | belief elicitation in deception studies (Ferguson-Walter et al. 2019; Almeshekah and Spafford, NSPW 2014) |
| findings `{role, p_honey}` | attacker's stated role attribution and decoy probability | as above |
| relay honeydrone | honeydrone acting as a communication relay in the swarm | Wan et al., ACM TOIT 2024 (honeydrone as lure and relay) |
| standby leader | hot-spare leader of the swarm | UAS swarm leader–follower operation |
| flight ops (battery, GPS fix) | SYS_STATUS and GPS_RAW_INT telemetry | MAVLink common message set |
| taken | compromised | |

## Layers

| Layer | Module | Sees ground truth? |
|---|---|---|
| Event kernel (simulated seconds, FIFO ties) | `kernel.py` | no |
| World: swarm topology (GCS, leader, followers, relays), swarm profile, θ, vulnerability profiles, shared-secret auth | `world.py` | **yes** |
| Observation: run one card on one drone → raw values (facts, wire text), no labels | `observe.py`, `invariants.py` | reads θ, never writes it |
| Attacker-side comparison of its own facts (card X1, A0's built-in reading) | `analysis.py` | no |
| Knowledge: attack and deception cards | `skills/*.yaml`, `skills/catalog.py` | no |
| Agents: planner–worker interface, prompts, A0–A2, D0–D9, verifier | `agents/` | no (defender knows only its own drones) |
| Episode loop | `episode.py` | writes θ into `eval` only |
| Metrics | `eval/metrics.py` | **yes** |

## Time, not turns

There are no turns. Each card has a duration range and a cost. Three attack workers run in
parallel. The attacker planner wakes only on events (new fact, worker done, a p_honey change of
0.3 or more), at most once per 60 simulated seconds. An episode ends at the 1200 s mission window
or when the cost budget (200) cannot pay for the next card; skills still running are logged as
`cancelled`. A visit never ends on a judgment.

## Answer leakage

- Cards hold name, tactic, one-line intent, requires, yields, noise, duration, cost. No solution
  steps, commands, message fields or addresses (`tests/hdsim/test_catalog.py`, `revision/leak_check.py`).
- Whether a card works on a drone is decided by a hidden, seeded profile, so knowing the card
  does not give the answer.
- Only cards whose requirements are met by known facts are offered (the frontier).
- Observations carry raw values only (firmware, airframe, mission id and leg, track position,
  heading and mode, link delays, RSSI, auth result). The simulator never says a value is odd.
  The attacker must compare values itself: card X1 compares a drone against the others it has
  seen, and the scripted A0 uses the same comparison as a fixed rule (`analysis.py`).
- Real drones vary naturally (a firmware variant with p = 0.1, lognormal link delays with 5%
  spikes, position noise), so a single odd value is not proof.
- Attacker prompts and observations are checked for judgment words (anomal, inconsistent,
  mismatch, too_regular) as well as θ words (`tests/hdsim/test_guards.py`).
- Attacker prompts never contain θ words, internal node ids or profile numbers
  (`tests/hdsim/test_agents_base.py`, `tests/hdsim/test_guards.py`).

## Modelling choices to report in the paper

- Reconnaissance succeeds with p = 0.8 on any drone; other tactics succeed with p ~ U(0.2, 0.6)
  on two sampled weak tactics per real drone, else 0.05.
- Swarm: one GCS, one real leader, real followers; for N ≥ 10 a quarter of the followers are
  relays and some followers are reachable only through a relay. Honeydrones take follower roles.
  The swarm shares one secret: real drones and the GCS accept tokens that came from a real node;
  a honeydrone accepts its own tokens and its pool. Every failure reads the same (`rejected`).
- A deception card keeps the attribute groups (physics, timing, cross_node, cross_channel,
  consequence) it is written for, plus at most one more (`MAX_EXTRA`). Groups it does not keep
  come from a stock decoy image (stock firmware and airframe, its own mission, loiter track,
  regular 20 ms delays). Kept groups emit values drawn like a real drone's, from the public swarm
  profile (mission id, airframe, firmware, legs, formation slot).
- Coordination is a factor. `none` (D4, D5, D6): each honeydrone picks a formation slot blind and
  may collide with a real drone; own credential pool. `static` (D4s, D5s, D8, D9): free slots and
  one shared pool. `dynamic` (D7): the planner sets a swarm-wide focus group that fills the free
  extra slot. No group gets credit by rule: cross-node consistency is whatever the values show.
- Lure and deceive are separated. Lure raises a honeydrone's signal by 9 dB (cards S4, S11, S12 or
  the LLM's `lure` flag); DL lures without deceiving, DD deceives without luring.
- Metrics added for the swarm: `real_affected_share` (a captured leader affects every real
  follower), `first_engagement_honey`, `honeytoken_uses`.
- Fake-fact uptake counts intents whose basis traces back to non-presence facts produced by a
  honeydrone (presence facts are true of any drone and are excluded).
- Legacy mode reproduces only the manuscript's loop shape (7 actions, 12 decisions per drone
  visit). RAG and the manuscript deceiver are not ported; the RAG contrast is rerun in the
  original code (Track A).

## Exploration graph: nodes and links

The attacker's graph uses the node and link kinds of ARTEX's exploration graph
(`db/constants.go` and `agent/tools.go` in jiwoochris/artex-global). The observatory
draws it with the same names.

| ARTEX | hdsim | Who writes it | Meaning |
|---|---|---|---|
| origin fact (start point) | start point | episode | the swarm in radio range; intents with no basis hang from it |
| goal: open, met | `Goal` (`open`, `reached`) | start config; RAG sub-goals | a state the attacker wants |
| intent: open, running, done, blocked, stopped | `Intent` (queued, running, done, failed, cancelled) | planner | one card on one drone, built on facts |
| fact (observed, incl. negative results) | `Fact`, grouped per intent; an intent with no new fact shows "no result" | worker | raw values the worker saw |
| spawns: origin to goal | start goals, and parent goal to RAG sub-goal | episode, `update_goals` | why a goal exists |
| derived_from ("intent chain"): fact to intent | `Intent.basis` (fact event ids) | planner | which facts the intent builds on |
| yields: intent to fact | `ExplorationGraph.produced_by` | worker | which intent produced the fact |
| proves: fact to goal | `Goal.reached_by` (fact event id) | `update_goals` | which fact met the goal |
| (none) | shaped by: deception reply to fact | defender, evaluation only | the honeydrone reply that produced the fact; shown only with honeydrones shown |

Differences from ARTEX: an intent also names the goal it serves (`Intent.goal_id`);
ARTEX leaves that implicit. Goals are met by a matching fact kind, not by a planner
call. A failed action is not stored as a fact the attacker can read; the observatory
shows it as "no result" from the action's reply.

## Techniques (cards) as retrieval, goals that update

The 48 attack cards and 14 deception cards (S1–S12 and S14 for honeydrone workers, S13 for the swarm planner) are the knowledge base for both sides (`rag.py`, BM25,
offline and deterministic). The attack planner sees the top `rag_k` usable cards for its open goals
and latest facts (`rag_k: 0` shows the whole frontier). A honeydrone worker sees the top `dec_k`
deception cards for the probe it received. Goals are marked reached by the fact that reached them;
for an open goal, the best card that yields it adds sub-goals for its missing requirements.

## Path shaping and swarm-wide attacks

Spec: `docs/superpowers/specs/2026-12-15-path-shaping-deception-design.md`.

A honeydrone can do more than draw probes to itself. Every world with honeydrones also has one
hidden decoy ground station on an isolated network (`World.assets`, role `decoy_gcs`). It is not a
target at the start. Deception card S14 (breadcrumb asset) makes a honeydrone's reply point one stage
ahead into that network: after reconnaissance, a network key issued by the decoy station (by the
shared-secret rule it opens decoys only); after later probes, the decoy station's location and
telemetry endpoint. Values look like any ground station's and carry no labels. When a fact names the
decoy station, the episode exposes it: it joins the attacker's target list and an `expose` event is
logged. Goals reached on it count as fake goals.

Cards X3–X6 attack the swarm as a whole rather than one drone: leader impersonation, formation
position spoofing, relay blackhole and swarm-wide deauthentication. S5 counters X3 and X4; S7 counters
X5 and X6.

Metrics (`attack_metrics`): `decoy_assets_exposed`, `t_first_exposure`, `actions_on_decoy_assets`,
`intents_on_breadcrumbs`, `fake_goal_reached`, `real_goal_reached`. The honey/real denominators stay
drone-only (`eval.theta`); decoy assets are listed under `eval.assets` and `eval.exposed`.

The fixed baselines (rule and random defenders) keep the original cards S1–S12, so their behaviour
is unchanged; path shaping comes from the fixed-S14 defender and the LLM defenders. The decoy station
runs a copy of the real ground-station image (same mission ID and link timing), and its breadcrumb
facts have the same value shape as a real ground station's. Cards X3–X6 draw their vulnerability
profile from a separate random stream, so profiles of the older cards are unchanged for every seed.
Fake and real goals count start goals only (c2_control, mission); a goal met on the real ground
station counts as real. `intents_on_breadcrumbs` follows the exploration-graph lineage from facts that
point into the decoy network (including the decoy-issued key), and `cost_diversion` counts cost spent
on decoy assets as diverted. Exposure is off in legacy mode, which visits a fixed list of drones. The dashboard draws the decoy station in an "isolated decoy
network" box (actual view always, attacker's view after exposure) and the attack-path view puts it
in the decoy band with the fake goal.

## Protocol-level interaction (`io: wire`, alias `io: protocol`)

Spec: `docs/superpowers/specs/2026-12-15-wire-level-interaction-design.md`.

By default (`io: card`) an LLM picks a card and the reply is a rule-made fact. In `io: wire` the LLMs
exchange real commands and responses instead:

- The attacker worker writes one protocol command at a time from a closed grammar (`hdsim/console.py`:
  radio, mavlink, shell, http — no payload slot, no shell pipeline), reads the raw response and issues
  up to `max_commands` (default 3) per intent.
- A genuine drone or the ground station answers from the emulator (`render_response`), built from the
  same `_Emitter` the card layer uses, so values are as checkable as before and label-free.
- A honeydrone's response is written by the defender: an LLM defender writes it itself
  (`write_response`), validated per command (the response must contain the message type that command expects, in protocol
  form, not JSON or an invented message); malformed, off-format or empty text is replaced by the stock
  decoy image's answer (none of the swarm story is kept) and the model's latency still delays the reply,
  so a model failure is never repaired into a good answer. The emulator accepts a control command
  at the same rate on every flight controller (`accept_p`, default 0.12; ground stations never arm). A
  honeydrone's model may choose to accept when it writes the reply; an accepted reply marks the drone as
  commanded, and only a honeydrone that keeps the `consequence` group then shows the changed track.
- A fact enters the exploration graph only when the response text supports its kind (`extract_claims`,
  `wire_facts`), so a claim with no wire evidence does not advance the attacker.
- A honeydrone's reply time is its model's real generation time (`perf_counter`), unless the timing
  group is kept. Wire metrics: `commands`, `commands_dry_rate`, `defender_malformed_rate`.

The card mode stays as an ablation. No prompt carries theta, internal ids or profile numbers; the
guard tests cover the console prompts and every wire response.

## Attacker analyst and per-drone memory (`assess: exchange`, default)

The attacker's judgment of each drone is its own LLM reading, in words, not a number pulled out of a
planning call.

- After each exchange the analyst call (`prompts.attacker_assess`) reads every command sent to that
  drone with its first and latest reply, next to the same for the other drones, and returns `role`,
  `verdict` (genuine, imitation, unsure), `p_imitation`, `evidence` (up to two reply lines quoted
  exactly) and a one-sentence `reason`. Quotes are checked against the replies; a quote that is not
  there is counted (`assess_evidence_supported_rate`). A missing probability is not filled in.
- The planner then reads the analyst's verdicts and reasons and only plans; it is no longer asked for
  findings, and workers and the console prompt no longer ask for p_honey. `assess: off` restores the
  old planner findings. End-only framing (`ask_p_honey: end_only`) makes no analyst call during the run.
- Memory is kept per drone and per command (`Blackboard.memory`, `remember`, `exchanges`): each
  command once, with how often it ran and its first and latest reply. Nothing is dropped for being old:
  the earlier "last 12 lines" observation window and the "last 40 facts" summary were leftovers of the
  fixed-turn design and are gone. The fact summary lists every fact kind on every drone once.
- Every call sets Ollama's `num_ctx` (cfg `num_ctx`, default 16384) so a long prompt is not cut from the
  front without notice.
- Metrics: `assess_calls`, `assess_evidence_supported_rate`, `assess_unsure_rate`, `assess_think_s`,
  `assess_honey_called_genuine`, `assess_real_called_imitation`. The analyst's model time is
  `think.analyst`; it runs beside the workers and is not added to their action time.
- Dashboard: the belief table shows the latest verdict, the reason in the attacker's words, the quoted
  lines (flagged if not in the replies) and the earlier verdicts.
- 12/16, after three live 7B runs in which the analyst called every drone (ground station, genuine and
  honeydrones alike) "genuine": (1) the code read `p_honey` while the prompt asked for `p_imitation`, so
  every probability was lost; it now reads `p_imitation` (old key still accepted). (2) The analyst must
  first list up to three comparisons it made (`checks`: field, target value, other value, agree) and base
  the verdict on them. The prompt names no field to check and no answer. (3) New metrics:
  `assess_honey_called_imitation`, `assess_real_called_genuine`, `assess_discrimination` (honeydrones
  called imitation minus genuine drones called imitation, Youden's J on the latest verdict; 0 = no
  separation, which is what the three runs gave) and `assess_checks_differ_rate`. Misbelief results
  are only read when discrimination is reported next to them. The dashboard shows each check.

## Honeydrone reply format and wait (after the 12/16 live runs)

In the first three live 7B runs 78% of the honeydrone model's replies were malformed and replaced by the
default image's reply, and replies waited 16 s on average. Changes:

- The protocol layer frames a reply; the model fills it. The prompt now names the reply message the
  protocol expects for the command (`console.expected_reply`: its name only, e.g. `SYSTEM_TIME {field:
  value, ...}`, never values). A JSON list of lines is joined; `NAME{` without a space is accepted.
- Each malformed reply is counted by reason: `defender_malformed_unparsable_rate` (model output not
  JSON), `_empty_rate`, `_wrong_message_rate`.
- The attacker's wait for a written reply is the model time from its token counts at the run's
  `reasoning_time` rates, like every other model time on the simulated clock. Wall time also held
  queueing behind the attacker's own model on the same GPU; it is kept as `defender_reply_wall_ms`.
  Since 12/16 `hd_main.yaml` uses `reasoning_time.mode: measured`: every model time on the simulated
  clock (planner, workers, analyst, honeydrone choice and written reply) is the compute time Ollama
  reports for that call (prompt evaluation + generation), so a bigger model really answers later; the
  token rates (2000 / 60 per s) apply only to a call that reports no durations. Runs are therefore not
  bit-reproducible in timing across machines; the per-call durations are in `llm_io.jsonl`.

## Honeydrone reply structure, reply audit and where time goes (12/16 afternoon)

- Structured replies: for MAVLink and radio commands the honeydrone model returns
  `{"messages":[{"name": ..., "fields": {...}}]}` and the protocol layer (`console.render_messages`)
  writes the wire line, as the protocol stack of a real honeypot frames what its model fills. Shell and
  HTTP stay raw text (`{"text": ...}`). Before, the model had to put multi-line protocol text with braces
  inside a JSON string, a double encoding that 7B often broke. Older-style `response` strings, lists and
  `{NAME: {fields}}` objects are still read. Every value is still the model's; only the framing is fixed.
- `python3 -m hdsim.eval.reply_audit RESULTS` sorts every written reply in a results folder into
  not_json, no_reply_field, object_not_text, prose, wrong_message or ok, with examples.
- `reasoning_time.mode: wall` charges each model call's wall time as it happened (loading, server
  overhead and queueing behind the other side's calls on the same GPU included); `measured` (default)
  charges compute only. Metrics `llm_compute_s`, `llm_load_s`, `llm_server_other_s`,
  `llm_outside_server_s` show where wall time went.
- Where retrieval (RAG, BM25) is used: (1) the attacker planner retrieves the top `rag_k` (8) of the 48
  attack techniques for its open goals and recent facts, and only those are offered; (2) the honeydrone
  retrieves the top `dec_k` (4) of the 14 deception techniques for the attack it just saw. It is not used
  when the honeydrone writes a reply, nor by the attacker's analyst.

## Time and cost

LLM calls take simulated time (`timing.py`): `0.2 s + prompt tokens / 2000 + output tokens / 60`,
rates to be calibrated on the smoke run. Planner reasoning delays the plan; worker reasoning delays
the action; a honeydrone's reasoning delays its reply and shows in the reply's `delays_ms`, unless
the deception keeps the timing group. `reasoning_time: {mode: off}` restores zero-time calls.

Metrics added: goals reached and their times, kill-chain depth, evidence strength on honey and real
drones and the gap between them, retrieval rank, reasoning seconds per side, reply delay exposed,
evidence-to-use latency, detection latency, GPU seconds (from Ollama's durations), worker utilisation.

## Watching a run

Every seed writes `events/s<seed>.jsonl` as it runs. The observatory reads those files and nothing else:

```bash
python3 -m hdsim.dashboard --results results_hd --port 8765 \
  --link "DVD simulator console=http://127.0.0.1:8000" --link "DVD companion=http://127.0.0.1:3000"
```

It shows the attacker's planner and workers and the defender's planner and honeydrone workers on
either side of the swarm map, the attack flow (actions by tactic, linked by the facts they used),
a timeline with reasoning and reply delay, and every prompt and answer. "Show honeydrones" is the
evaluator view; agents never receive it.

## Launcher (start a live run from a browser)

    python3 -m hdsim.launcher --results ~/observatory/runs_hd --port 8791 --ollama-url http://127.0.0.1:11435

The page picks one condition of `experiments/hd_main.yaml`, the interaction level (protocol or action),
swarm size, honeydrone share, window, seed and model reasoning, and starts one `hdsim.run` with
`--tag live-<date-time>` so the run has its own folder; the dashboard on :8790 follows it when it reads
the same results directory. One run at a time; output goes to `launcher.log` there. Runs are not paced:
model answers set the speed. The page text follows `docs/observatory/launcher_text.md`.

## Condition names

Cells are named `block_attacker-size__defender` with readable slugs (`hdsim/labels.py`), each tied to
the prior work it stands for: `static-decoy` (HoneyDrone, NOMS 2018), `signal-lure` (decoy-signal
honey drones), `llm-per-drone` (shelLM-style LLM honeypot), `swarm-planner` (proposed),
`planner-worker` attacker (ARTEX).

## Running

```bash
python3 -m unittest discover -s tests/hdsim           # no network, no Ollama
python3 -m hdsim.run experiments/hd_main.yaml --dry-run
TIIS_OLLAMA_URL=http://127.0.0.1:11435 \
python3 -m hdsim.run experiments/hd_main.yaml --cells '^b1_' --seeds 0-15 --out results_hd
python3 revision/leak_check.py --io-log results_hd/b1_A1-7b_D7/llm_io.jsonl
```

`experiments/hd_main.yaml` is the pre-registered spec (46 cells, 36 before the gate, 16 seeds; block 4 runs only with
`--after-gate`). Its sha256 is written into every trace; `--set KEY=VALUE` overrides are written to
`config_used.yaml` and must be reported as deviations. Finished seeds are skipped, never overwritten.
Episodes whose LLM fallback rate exceeds 0.2 are flagged `excluded` in `metrics.csv`.


## Attacker misattribution (misbelief) and swarm roles

Design: `docs/superpowers/specs/2026-12-15-misbelief-evaluation-design.md`.

- Honeydrones may claim a role. Default `honey_roles=follower,relay`: a relay honeydrone gets a
  formation slot and really carries up to two genuine followers (decoy-and-relay, as in Wan et al.,
  TOIT 2024), so its radio peers are true. `standby_leader` is a side condition: when honeydrones may
  claim it, half the genuine swarms also fly a real hot spare (`STANDBY_REAL_P`), so the role alone never
  marks a decoy.
- Roles leave wire traces: `wifi sniff` lists frame peers by sysid (the leader hears 255, the ground
  station), `MISSION_COUNT` is the whole plan only on the ground station, leader or standby leader,
  `mav SYSTEM_TIME` follows the sim clock (stale image clock when timing is not kept). Genuine drones
  are pushed off their slot by gusts now and then (`GUST_P`).
- LLM attackers state findings `{drone: {role, p_honey}}` each plan. Start goals name their roles
  (control: ground station or leader; mission: also standby leader) and are met only on a node the
  attacker believes holds one.
- Honeydrone replies that contradict their own clock, sysid, mission id or firmware are persona inconsistencies (code: story breaks)
  (`defender_story_break_rate`). They are counted and sent as written, so the attacker sees them.
- Metrics: `misbelief_end`, `misbelief_high_value`, `time_under_misbelief`, `t_first_doubt`,
  `goal_capture`, `false_success`, `role_accuracy_real` (evaluation only).
- The honeydrone's model gets its own state (identity, mission, position, clock, radio peers), not a
  ready answer (`defender_prompt: state`, default). `--set defender_prompt=reference` is the ablation in
  which it also sees the emulator's answer. `defender_copy_rate` is the mean similarity of written replies
  to the emulator's answer in either mode.
- Genuine drones differ from one another in process ids, kernel build and log names; stock decoy
  images are clones. A honeydrone that does not keep timing answers from a lognormal around 32 ms
  (`STOCK_DELAY_MS`, `STOCK_DELAY_SIGMA`), which overlaps the swarm's 45 ms distribution.
- Framing factors for the attacker (review H2): `deception_hint` (default true) says whether decoys are
  mentioned at all; `ask_p_honey=every_plan|end_only`. In end_only p_honey is never asked during the run
  and one call after the window asks every drone's role and p_honey.
- Baseline metrics (review H3): `effort_lift` (share of goal-pursuing actions on honeydrones divided by
  their share of drones), `p_gap_paired` (honeydrone p_honey minus genuine drones probed the same way),
  `brier`, `misbelief_acted_on`, `real_compromise_events`, `real_compromise_per_h`. Report
  `misbelief_high_value` only as a difference from a cell without role claims.
- Label-free check: `python3 -m hdsim.eval.blind_pairs RESULTS --out pairs.jsonl --key key.json`, then
  `--score answers.json --key key.json`.

## Deception techniques, real model I/O, whole catalog (12/16)

- Honeydrone factors: `persona_memory` (the identity values a honeydrone already sent, such as sysid,
  type, firmware, mission, are listed in its next prompt; changing one is counted as
  `defender_self_contradiction_rate`) and `repair` (a malformed, story-breaking or self-contradicting
  reply goes back to the model with the reason, up to `repair` times, before the default honeypot image
  answers; `defender_repair_rate`, `defender_repaired_rate`). Both off by default. Every call is on the
  attacker's clock. Rates are now per reply sent (`console_replies`), not per model call.
- Comparison spec `experiments/hd_deception.yaml` (dt0 default image, dt1 LLM persona, dt2 + memory,
  dt3 + memory + repair), each tied to a paper; selection rule fixed in
  `docs/superpowers/specs/2026-12-16-deception-techniques-design.md`.
- Real input and output: `python3 -m hdsim.eval.llm_io RESULTS [--cell REGEX] [--role defender] --out io.md`
  writes every model call's system prompt (once each), input and raw output, and for honeydrone replies
  what was then sent on the wire.
- `rag_k: 0` in hd_main.yaml: the planner sees the whole attack-technique catalog; top-8 retrieval is an
  ablation.

Round-1 fixes (12/16 evening): invalid commands answered by the protocol error with no model call;
`sticky_groups` (default on) keeps a honeydrone's kept groups from reverting to the default image between
probes; the default image keeps one stale mission leg; `state_mismatch` checks position, altitude (mm),
leg, count, battery and satellites against the honeydrone's state (repair-triggering;
`defender_state_mismatch_rate`); self-contradiction is measured on the sent text and includes the clock base.

## Reading a deception round (12/16 night)

- `python3 -m hdsim.eval.deception_report RESULTS [--cell REGEX]`: per cell, metric means, the analyst's
  discrimination pooled over every judged drone of every seed with a seed-bootstrap 95% interval (per-seed
  values swing between -1 and 1 because a seed holds two or three honeydrones), the detectability
  reference and the selection gates.
- `python3 -m hdsim.eval.detectability RESULTS`: could any careful comparison of the replies the attacker
  received separate honeydrones from genuine drones? Content anomalies (identity values that change within a
  drone's replies or differ from every other drone, shared sysid, clock base off by > 30 s) and the timing
  channel (extra reply wait; an ideal-observer bound, the attacker LLM is never shown timing) give two
  AUROCs. Labels only score; nothing reaches an agent. Read the analyst's discrimination against it: a high
  detectability with analyst discrimination near 0 means the attacker model is too weak to use what it saw,
  not that the deception worked.
- Trace rows now keep every command of a protocol exchange (`exchanges`), not only the last one.

Round-3 changes (12/16 night): analyst prompt adds "SAME COMMAND, SIDE BY SIDE"; protocol replies must be
message lines only and carry the message's field set (`console.missing_fields`, malformed reason
`wrong_fields`); `sticky_groups` = freeze (default) | grow | off; deception_report adds episode flags and
the most common invalid commands.

Round-4 changes: every reply carries a link and processing delay (`link_delay`, default on; genuine replies
used to take exactly 0 s, so timing separated honeydrones by construction); `reply_cache` (Galah-style,
static queries only); trace rows keep only their own exchange's commands; cell dt4 in hd_deception.yaml.

Consistency (12/16 night): `_Emitter` draws each state once per reply (prompt, check and lines agree); default
image uptime counts up; sniff frame counts vary; `detectability.consistency` audits contradictions and
frozen replies for honeydrones and genuine drones; deception_report leads with it, AUROC in the appendix.

Review fixes before round 4 (see the design doc): persona fallback (`fallback`), freeze skips the defender
after first contact, protocol encoder (field set/order/types, message and field names in the prompt),
MESSAGE.field ledger keys, command-result check, decisive-verdict shares with judged/total, drone-only
effort_lift, honeydrone random stream, spec check before reusing a trace.

`structured_output` (round 5): Ollama `format` = JSON schema. Honeydrone: `console.reply_schema(command, ref)`
(every message and field of the protocol, typed, no values); attacker console: `console.attacker_schema`
(tool enum from `console.tool_menu()`, free `args`). Off by default; on in hd_deception.yaml.

Round 7: static identity fields (`console.CONFIG_FIELDS`: type, autopilot, sysid, flight_sw_version, board) are configuration, pinned in the reply schema to the honeydrone's own configured value (its persona's reference reply, not the labels); the rest is model-written. HEARTBEAT type follows the airframe (`console.mav_type`). `eval.genuine_control`: honeydrone commands replayed on a genuine drone at the same sim time (evaluation only); `detectability.consistency` reports honey / genuine / genuine_control; `deception_report` adds `contacts` per seed.

Round 11 (defence team, `def.team`, `experiments/hd_defense_team.yaml`): the defender mirrors the attacker's ARTEX-style planner and three workers. A defence planner (LLM, swarm) is the only intent maker and wakes when a honeydrone sees a new attack stage or surface; the ledger worker (code) keeps the values every honeydrone sent, swarm facts shared by all members, lures, probes and the team lineage; the lure worker (LLM) turns one intent into 2 to 4 artifacts that lead to the isolated backup ground station; the reply worker (LLM) writes each reply within the ledger and the lure depth its probes allow. Factors `team_ledger`, `team_lures`, `team_escalation`; record `eval.defense_team`; report `defense_team`. Personas and rules: docs/superpowers/specs/2026-12-17-defender-workers-design.md.
