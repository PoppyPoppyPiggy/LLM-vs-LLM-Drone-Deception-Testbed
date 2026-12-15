# Wire-level interaction: LLMs exchange real commands and responses

Date: 2026-12-15. Status: draft, recommended option of the open decision "where do genuine drone
responses come from" (emulator). Branch `revision/planner-worker`.

## Why

Today an LLM only picks a card, and the reply is a rule-made fact. 민성: picking cards has no value
for the paper or for the testbed. Reviewer 2 also said the attacker sees a scalar, not a response.
After this change:

- the attacker LLM writes concrete commands;
- it reads raw response text and decides what it learned;
- a honeydrone's response is text that the defender LLM writes itself.

## Goals, non-goals

- Goal: attacker and defender LLMs interact through text on four drone surfaces. Every command and
  response is recorded, so a run can be read like a console log.
- Goal: genuine drones and the ground station answer from a deterministic, seeded emulator built from
  world state. Their answers are as checkable as today's facts.
- Goal: keep today's experimental factors, which are deception cards, invariant groups, coordination
  and swarm planning. They become inputs to what the defender LLM writes, not outputs.
- Goal: keep the card mode as an ablation (`io: card`), so the paper can compare abstract and
  wire-level interaction.
- Non-goal: real sockets, real tools or DVD containers. That is option 2 or 3 of the decision and needs
  separate approval.
- Anti-goal: exploit payloads or DVD solution steps in prompts, cards or emulator.
  - The emulator answers ordinary protocol requests.
  - A weakness is a world-profile probability that a request class is accepted, as today.

## Surfaces (closed grammar, parsed before anything runs)

| Surface | Attacker writes | Genuine side answers from | Fact kinds it can support |
|---|---|---|---|
| radio | `wifi scan`, `wifi join <ssid> <key>`, `sniff <s>` | swarm Wi-Fi cell, ledger keys | rf_presence, wifi_access, wifi_psk, gcs_located, client_traffic |
| mavlink | `mav <MESSAGE> [field=value ...]` (public MAVLink message names) | vehicle state: params, mission, mode, position at sim time t, link delay | mavlink_endpoint, mavlink_version, params, mission, telemetry_stream, telemetry_series, c2_control |
| shell | `sh <command>` on the companion computer after login | small fixed file, process and service table | companion_shell, ros_graph, logs, firmware_image |
| http | `http GET/POST <path> [body]` on the companion web UI | fixed routes, login form, credential ledger | companion_found, web_creds, video_stream |

Anything outside the grammar gets `error: unknown command`. That costs time, and nothing runs.

## Loop

1. The planner keeps today's role and still plans with cards. A card is now a goal-level intent ("get
   the parameter table of d3"), not an action.
2. The worker LLM turns one intent into at most 4 commands, one at a time. It reads each response and
   returns JSON: `{"command": "...", "done": bool, "claims": [{"kind", "value"}], "p_honey"}`.
3. The episode routes the command to the target.
   - Genuine drone or ground station: the emulator renders text.
   - Honeydrone or decoy asset: the defender LLM writes the response. Its prompt holds:
     - the command;
     - this drone's recent transcript;
     - its persona (story);
     - the retrieved deception cards, as strategy text;
     - the reference values a genuine member would show now, but only for the invariant groups it
       maintains (cross_node gives the shared mission, physics gives the slot position at t, and so on).
4. The same protocol parser validates the defender's text.
   - Malformed lines are dropped.
   - If nothing valid is left, the stock decoy image answers. That answer is the emulator with the
     decoy profile, so it is detectable.
5. Claims go into the exploration graph only when the parser finds support for that kind in the
   response text. For example, `c2_control` needs a `COMMAND_ACK ... result=ACCEPTED` for a mode or
   arm command. Unsupported claims are counted and dropped, which stops progress the attacker only
   imagined.

## Labels and leakage

- No prompt contains theta, internal ids or profile numbers. The defender knows it is a decoy, and
  only the defender.
- Tests extend the current prompt guards to the new prompts.
- `revision/leak_check.py` scans recorded prompts for DVD solution text.

## Timing and cost

- Each command costs time on the sim clock: the attacker's reasoning tokens plus the target's reply
  time.
- A honeydrone's reply time is its model's real generation time (perf_counter), unless the timing group
  is kept by a pre-written script. This is the compute confound Reviewer 2 raised, now measured.
- Budget is counted in commands (default 1 cost unit each) plus card cost at the intent level.

## Metrics added

- `commands`: commands per run and per drone.
- `unsupported_claim_rate`: attacker claims with no support in the text.
- `defender_malformed_rate`: honey replies that fell back to the stock image.
- `transcript_tells`: inconsistencies the evaluator finds in honey text against the swarm reference.
  Same feature groups as today, computed from text. The evaluator never sees the generator's choices.
- Existing goal, fake/real goal, exposure and AUROC metrics are kept.

## Dashboard

- A console panel per drone shows the attacker's terminal: command lines and raw responses.
- In the actual view, text a honeydrone LLM wrote is marked, and fallback answers are flagged.

## Phases

1. Grammar and parser, emulator (vehicle, companion, web, radio), worker loop, honey responder with
   validator and fallback, claim support, prompts, offline tests with FakeLLM.
2. Console panel in the observatory and demo.
3. 7B smoke run on the PC. No 14b or 35b until 7B is clean.

## Left to the builder

- Exact parameter list and values: about 40 common ArduPilot parameters with plausible defaults,
  varied per drone by firmware.
- Shell command coverage: about 15 read-only commands.
- Rendering format: one message per line, `NAME {field: value, ...}`.
