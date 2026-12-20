# Swarm digital twin: ArduPilot SITL drones over an OMNeT++/INET mesh

Status: design for review (민성 approved the direction on 2026-12-17: live SITL twin, network twin; simulator
chosen OMNeT++/INET after the PC survey). Applies from round 12; round 11 is not changed.

## 1. Why

Three things in hdsim are set by the designer, and reviewer R2's circularity point lands on all three:

| Today (hdsim) | Where | What a reviewer can say |
|---|---|---|
| Genuine drones answer from an emulator the authors wrote | `console.render_response`, `_Emitter` | "Honeydrones are compared with your own model of a drone, not with a drone." |
| Link delay is a lognormal (median 45 ms, 5 % slow tail), RSSI is drawn at random | `observe.py` `link_delay_s`, `rssi` | "The timing and network-place cues are hand-set." |
| Swarm motion, relay paths and sniffed frames come from the same code | `world.py`, `console._render_mavlink` | "Network place and traffic cannot betray anything you did not program." |

Rule from 민성 (12/17): never lower the paper's quality for ease of implementation. Every choice below takes the
higher-fidelity option unless a rule forbids it; where one does, the document says which rule.

## 2. Goals, non-goals, boundary

Goals
- G1. Genuine drones are real flight software: ArduPilot SITL (ArduCopter 4.4.4, the DVD image) flying the swarm
  mission. Their telemetry, parameter tables, firmware identity, mission, clock and response timing come from the
  firmware, live, in the same run as the honeydrones.
- G2. Honeydrones fly a SITL body of the same image, so their physics come from the same source as the genuine
  drones; the defender LLM writes only the interactive replies, checked against the honeydrone's own live body.
- G3. The swarm network is a twin: 802.11 ad hoc, multi-hop routing (AODV), mobility from the drones' live
  positions, in OMNeT++ 6.0.3 / INET 4.5.4 emulation. Delay, loss, contention, hop count and RSSI come from the
  model, and the swarm's own MAVLink traffic really crosses it.
- G4. A validation section for the paper: twin vs real Linux 802.11 stack (mac80211_hwsim), emulator vs SITL.

Non-goals
- No change to the attacker's code or prompts (standing rule).
- No change to round 11.

Boundary (a rule, not an effort trade-off)
- The LLM attacker's commands never reach a live flight stack. AGENTS.md forbids executing live attack workloads
  or protocol injection, and Track C was declined for the same reason. In the twin the attacker is a node inside
  INET: its probes are simulated packets that contend with the swarm's real traffic and terminate at the target's
  INET node. The reply is produced from the target's live state (G1, G2) and sent back through the twin.
- Enforced in the design, not only stated: probe packets are addressed to the `HdsimGateway` port of the target's
  INET host and consumed there; the external interface that binds an INET host to its container carries only the
  swarm's own GCS↔drone traffic, and a test asserts that no probe ever leaves through it. `SniffTap` is passive.
- Consequence for the paper: whether a control command on a genuine drone is accepted stays a rule
  (`link_auth` open | signed, as in r10/r11), not the firmware's own decision. This goes in threats to validity.

## 3. What the PC already has (survey 2026-12-17, read-only)

| Item | State |
|---|---|
| Host | 32 cores, 30 GB RAM (16 GB free with r11 running), 85 GB disk free (92 % used) |
| Kernel | WSL2 6.6 with `mac80211_hwsim`, `mac80211`, `cfg80211` loaded: virtual Wi-Fi radios available |
| OMNeT++ / INET | OMNeT++ 6.0.3, INET 4.5.4 with an emulation build (`~/inet-4.5.4-emu`); earlier twin `Digital_tiwn_by_omnet` passed real Docker packets through INET |
| DVD | full and lite flight-controller images; `arducopter -S --model + --speedup 1 -I0 --defaults copter.parm,drone.parm`, ArduCopter V4.4.4; lite emits MAVLink only on serial0 → unix socket |
| dvd_fanet testbed | mission image = pinned DVD flight controller + sshd + HTTP companion, MAVLink TCP 5760; L3 segments, no network simulator |
| Missing | pymavlink on the host, MAVProxy on the host, passwordless sudo (TAP/bridge setup needs 민성 once) |

## 4. Architecture

```
            hdsim (orchestrator, Python, paced 1:1 with wall time)
   attacker LLMs ─┐                                     ┌─ defender team LLMs
                  │ probe(src=atk, dst=d3, bytes, kind)  │ reply text (honeydrones)
                  ▼                                     │
        ┌──────────────── twin gateway (TCP, JSON lines) ────────────────┐
        │  OMNeT++/INET, real-time scheduler, emulation build             │
        │  nodes: attacker (simulated), GCS, d1..dN (each bound to a      │
        │  container through ExtLowerEthernetInterface / TAP)             │
        │  802.11 ad hoc, AODV, LivePositionMobility (fed by the mirror)  │
        └───────▲───────────────▲──────────────────────▲─────────────────┘
                │ real MAVLink  │ real MAVLink         │ real MAVLink
        ┌───────┴──┐   ┌────────┴──────┐        ┌──────┴────────┐
        │ GCS ctr  │   │ SITL d1..dk   │        │ SITL body h1..│  (same DVD image)
        │ pymavlink│   │ genuine       │        │ honeydrones   │
        │ + mirror │   └───────────────┘        └───────────────┘
        └──────────┘
```

Components
1. SITL containers (`deploy/twin/compose.yaml`): one per drone, honeydrone bodies included; DVD flight-controller-lite
   image (SITL built-in physics, no Gazebo/3D; 민성 12/17) pinned by digest, dedicated to this twin (never the
   TIFS project's DVD containers); `-I<i>`, `SYSID_THISMAV=<i+1>`, home offsets from the hdsim formation slot; MAVLink out
   on UDP to the GCS address through the twin (not on a bypass bridge). `--speedup 1`.
2. GCS container: pymavlink ground station (sysid 255). It is the swarm operator: arms and flies the formation in
   GUIDED mode along hdsim's `World` route and slots, fetches every drone's full parameter table, AUTOPILOT_VERSION
   and mission at start, keeps the standard data streams. This is the swarm's own legitimate traffic.
3. Mirror (inside the GCS, read-only): per drone, a time-indexed store of every message the GCS received, the
   parameter table, firmware identity, mission, and measured request→response times (e.g. PARAM_REQUEST_READ →
   PARAM_VALUE). It publishes live positions to the twin (mobility) and live state to hdsim.
4. Network twin (`twin/omnet/`): NED network with one host per container plus the simulated attacker host;
   Ieee80211 ad hoc, AODV, free-space + log-normal shadowing path loss (parameters stated in the paper),
   `LivePositionMobility` (new INET module: positions from the mirror feed, interpolated), `HdsimGateway` (new app on
   every host: receives probe/reply requests from hdsim, sends sized packets through the stack, reports delivery
   times), `SniffTap` on the attacker host (records frames it overhears, real swarm MAVLink bytes included).
5. hdsim twin mode (`hdsim/twin/`): `cfg twin: off | inet`. When on:
   - an attacker command becomes `probe` → the twin carries it to the target host; the delivery time is when the
     target "receives" it;
   - genuine target: `twin.responder` renders the reply from the mirror (live values, real parameter table, real
     firmware strings, real mission), after a firmware response time drawn from the mirror's measured times for
     that message type;
   - honeydrone target: the defender LLM writes the reply as today; the state it must be consistent with
     (`state_mismatch`, reply schema pins) is the honeydrone's live SITL body from the mirror;
   - the reply goes back through the twin; its arrival is when the attacker sees it;
   - `wifi sniff` returns frames from `SniffTap` (decoded with pymavlink), `wifi scan` returns BSS/RSSI as the twin
     computes them at the attacker's position.
   The emulator path stays for `twin: off`, so emulator and twin can be compared on matched seeds.
6. Defence team on its own bodies: the honeydrone controller (defence code, not the attacker) may change its own
   SITL body's mode or position to keep a reply true (e.g. it claimed LAND). Whether it does is part of the reply
   worker's decision and logged; it is the defender acting on its own asset. (Open question Q1.)

### 4a. Settings fixed before r12 (added 12/17 after checking the code against the plan)

Each line is a value the paper states; none is tuned after a run.

1. Honeydrone bodies fly the slot their defender's story gives them (`Defender.attach` → `Story.slot`, seeded),
   not a world slot; the SITL body's home and GUIDED target come from that slot (unit 1 already does this in the
   fake twin). With `coordination: none` two honeydrones can draw the same slot; the second body then flies 5 m
   above the first and the episode logs `slot_conflict` (a real defect of that defence mode, left visible).
2. Two radios, as in fielded swarms. Drone ↔ drone and attacker: 802.11a ad hoc + AODV (channel 48, 5.24 GHz, 20 dBm; item 4). GCS ↔
   swarm: a separate long-range telemetry radio (RFD900/SiK class, 915 MHz, 64 kbit/s air rate, 30 dBm), because
   the formation flies up to ≈2.9 km from the GCS (speed ≤ 12 m/s × leg ≤ 240 s) where 2.4 GHz Wi-Fi does not
   hold. Each drone's companion forwards MAVLink between its two radios (mavlink-router style), so an attacker
   probe to the GCS travels mesh → nearest drone → telemetry radio. INET models the telemetry radio with its
   generic APSK radio at those values. (My call; 민성 can override.)
   2a. Telemetry topology (decided 12/17 after the first bring-up; 민성: "most valuable for the paper, with
   evidence"): one SiK pair per drone, each pair with its own NETID, as ArduPilot documents for flying several
   vehicles from one GCS (ardupilot.org "Multi-Vehicle Flying": a radio pair per vehicle, unique NetID per pair;
   default AIR_SPEED 64 kbit/s). Two 915 MHz SiK pairs with different hopping sequences coexisting in one band
   were flown by Li et al., Sensors 16(10):1696, 2016, doi 10.3390/s16101696. In INET each pair is a fixed
   128 kHz channel at 903 + 0.5 (i-1) MHz (FHSS with distinct NETIDs modelled as non-overlapping channels: an
   assumption, stated). The attacker has one listen-only receiver per channel (a wideband SDR capture). Rejected:
   one shared 64 kbit/s channel: measured on the twin, one drone at the ground station's requested rates offers
   ≈41 kbit/s, so 9 drones (≈370 kbit/s) cannot share it. A shared multipoint/mesh telemetry radio with a compact
   swarm protocol is the large-swarm alternative (Liu et al., IEEE TSMC 2022, doi 10.1109/tsmc.2020.3033935);
   it is not what a standard MAVLink GCS uses at 10 nodes, and is named as a limitation.
   2b. Stream rates: what the GCS requests, Mission Planner's defaults (attitude 4 Hz -> EXTRA1/EXTRA2, position,
   status, sensors, RC 2 Hz; MissionPlanner CurrentState.cs); the firmware's own SRn_* defaults are 0
   (ArduCopter 4.4.4 GCS_Mavlink.cpp), so frame.parm resets the image's bench SR0_* values. frame.parm also pins
   SYSID_THISMAV (the image's drone.parm sets 1 after --sysid).
3. Attacker position: an INET host that follows 150 m behind formation slot 1 at the formation's altitude
   (same rule as the fake twin). A ground-fixed attacker at the launch point is a sensitivity cell, not the main one.
4. Path loss (checked 12/17): Yanmaz, Kuschnig, Bettstetter, "Achieving air-ground communications in 802.11
   networks with three-dimensional aerial mobility", IEEE INFOCOM 2013, pp. 120-124,
   https://doi.org/10.1109/infcom.2013.6566747, measured 802.11a on channel 48 (5.24 GHz), 20 dBm, between
   quadcopters and to the ground: log-distance path loss with PL(1 m) = 46.4 dB and exponent 2.03 air-to-air
   (2.01 air-to-ground), small-scale fading Nakagami m = 4.05 when hovering (moving: m > 1, no single value).
   So the drone mesh runs exactly that radio: 802.11a channel 48, 20 dBm, alpha 2.03, Nakagami m 4.05; a
   sensitivity cell uses m = 1 (Rayleigh, the harshest fading). The 915 MHz telemetry radio has no measurement
   in hand: free-space (alpha 2.0) with Nakagami m 4.05, stated as an assumption in the paper.
5. Airframe and firmware follow what really flies. SITL runs `--model hexa|quad|octa` from the world's airframe
   (quad-x → `quad` with `FRAME_TYPE 1`); every drone runs DVD's ArduCopter 4.4.4 (Q2), so in twin mode the
   swarm firmware is the version the SITL reports in AUTOPILOT_VERSION and the emulator's 10 % minor-version
   variation is off. Reported as a twin vs emulator difference in V2.
6. Background traffic: the GCS requests the stream rates in DVD's `drone.parm` (e.g. SR0_POSITION 4 Hz,
   heartbeat 1 Hz), so probes queue behind the swarm's real load.
7. Response times. MAVLink: measured per message type by the mirror from the GCS's own requests. Shell (sshd) and
   HTTP on genuine drones: measured once per episode setup on the DVD companion container with benign requests
   only (TCP connect + banner, GET of the login page); never with attacker commands. Their reply content on
   genuine drones stays the designer model (emulator) and V2 says so; only MAVLink content comes from firmware.
8. Probes never reach a container: the attacker's command text is carried as a sized packet and consumed at the
   target's INET host; a genuine reply is rendered from the mirror, a honeydrone reply by the defender LLM.

## 5. Clock

- Twin cells run in real time: SITL `--speedup 1`, INET `cRealTimeScheduler`, hdsim paced 1:1 with wall time.
  An LLM's thinking is then real elapsed time on both sides, which is exactly what the attacker would see.
- How (built @kernel realtime mode): an event fires when the wall clock reaches its time; each handler runs as
  its own task, so one agent's model call does not hold back another agent's events; inside a handler `now` is
  that handler's event time, so the episode logic is identical to discrete-event mode (same seed and fake models
  give the same trace in both clocks, tested). Twin cells use `reasoning_time: wall`, so the model time an agent
  adds to its next event is the time that really passed, GPU queueing included. `eval.clock` reports how late
  events fired (lag p50/p99/max); a lag p99 above 1 s marks the episode for review.
- Lockstep was considered and rejected: SITL lockstep cannot stop the LLM's wall-clock time, so a lockstep clock
  would again need the token-rate model that R2 questioned.
- GPU contention: one run at a time on the GPU (no parallel smokes), and Ollama's own durations
  (prompt_eval, eval, load) are logged per call so queueing can be reported separately.
- Twin health is part of the clock: INET real-time lag (p99 over the whole episode must stay under 5 ms; max and
  count over 5 ms reported), mirror freshness (no drone silent for more than 3.5 s, the comm-loss limit of a ground
  station: QGroundControl VehicleLinkManager _heartbeatMaxElpasedMSecs; changed 12/18 from 1 s, which flagged
  ordinary gaps of a faded SiK link; every silence over 1 s is reported in eval.twin.mirror.gaps), SITL heartbeat
  rate. A breach marks the episode invalid and stops it; it is never silently continued.

## 6. Validation for the paper

| Check | Compares | Pass rule (fixed before the run) |
|---|---|---|
| V1 network (mesh) | INET twin vs real Linux 802.11 stack (mac80211_hwsim radios + wmediumd, same channel, positions and traffic) | **revised 12/18 before any comparison was looked at (민성 chose option "mesh PER + delay under load, SiK separately")**: (i) packet error rate at each tested distance within 0.05 absolute; (ii) under background load, one-way delay KS < 0.1 and median within 10 % at every distance, at three channel-occupancy levels, one per congestion class of Jardosh et al., IMC 2005, Sec. 5 (uncongested < 30 %, moderately congested 30-84 %, highly congested > 84 %; https://www.usenix.org/legacy/event/imc05/tech/full_papers/jardosh/jardosh_new_html/index.html): the class midpoints 15 %, 57 % and 92 %. Occupancy is channel busy time per second computed as in that paper (Eq. 2-8: DIFS + data frame + SIFS + ACK per frame), with the 802.11a OFDM 6 Mbit/s timings of the twin's mesh (IEEE 802.11 OFDM PHY: slot 9 us, SIFS 16 us, DIFS = SIFS + 2 slots, 20 us preamble+SIGNAL, 4 us symbols; each constant cited to the standard clause and to the INET/wmediumd source line that uses it). Background frames have the swarm mesh's measured mean MAC frame size (smoke_twin9: 65,096 B / 900 frames = 72 B); Poisson arrivals; the background sender stands at the swarm's measured nearest-neighbour spacing. The measured swarm load itself (0.75 frames/s, 0.016 % occupancy) is run too: PER and descriptive delay. Tested distances are percentiles of the inter-node distances measured in the twin episodes. Every constant has a cited source or a measured value (민성 12/20); none is chosen freely. The unloaded run is reported descriptively only: on an idle channel both stacks give a near-constant delay (INET sends at once on an idle medium; wmediumd adds DIFS + a fixed mean backoff), so KS between two point masses is 1 for any offset and says nothing. No tuning after seeing results. |
| V1b telemetry (SiK) | the twin's SiK link vs the SiK firmware's own timing (tdm.c window 7140 ticks, silence, round 236.8 ms, air rate 64 kbit/s, 57600 baud serial, as configured in radio.ini), as an analytic reference | idle one-way latency of 37 B and 280 B MAVLink frames: KS < 0.1 and median within 10 % of the reference; saturated throughput within 10 % of the reference maximum. This checks that the twin implements the firmware's algorithm; no SiK hardware is measured (stated as a limitation). mac80211_hwsim does not model SiK. |
| V2 genuine content | old emulator vs SITL mirror, field by field (sysid, type, autopilot, fw version, param count, mission count, clock, telemetry ranges) | table in the paper; emulator cells are reported as "designer model", twin cells as "firmware" |
| V3 genuine timing | emulator timing vs measured firmware response times | distributions reported |
| V4 consistency audit | contradictions and frozen replies on genuine drones | must be 0 in twin cells (a nonzero value = twin defect) |
| V5 twin health | real-time lag, mirror freshness, heartbeat gaps per episode | episode valid only if all within bounds |

## 7. Experiments (round 12)

- All r11 cells (e0, e1, e2, e3, e3n) in twin mode, seeds 0–9, N=10 (GCS + 9 drones, honey ratio as r11).
- Matched emulator cells (built: experiments/hd_twin.yaml): all five cells again with `twin: off` on the same
  seeds and code, so "emulator vs firmware" is reported for every cell, not only the best one (they run on the
  discrete-event clock and cost little).
- Network contention is now measured, not assumed: probe and reply times include queueing behind the swarm's own
  traffic; any Denial-of-Service card's effect on the swarm is reported from the twin.
- Wall time: 6 cells × 10 seeds × 900 s ≈ 15 h plus setup per episode; run overnight, one at a time.

## 8. Building it without errors

- Interfaces first: the gateway protocol (JSON lines: `probe`, `delivered`, `reply`, `arrived`, `sniff`, `scan`,
  `health`) is specified and tested with a fake twin before any OMNeT++ code.
- Offline tests (CI): fake gateway, fake mirror, recorded MAVLink fixtures; CI starts no Docker, OMNeT++, SITL or
  Ollama (AGENTS.md).
- Preflight gate (`python3 -m hdsim.twin.preflight`), run before every episode: all SITL heartbeats at the expected
  sysids, formation reached, parameter tables complete, INET lag within bound, mirror fresh, Ollama ready, disk
  space > 20 GB. Any failure stops the round with the reason.
- Smoke: one seed of e3 in twin mode, then V1–V5 on it, before the round.
- Disk: pcaps rotated and capped (summary statistics kept, raw capped at 2 GB per episode).
- One-time setup that needs 민성 at the PC (sudo): TAP/bridge creation, pymavlink install; written as a script
  with each command shown.

## 9. Work units

1. Gateway protocol + fake twin + hdsim twin mode wiring (`hdsim/twin/`), tests.
2. Mirror + GCS controller (pymavlink), tests on recorded fixtures.
3. SITL compose for N drones from the DVD image (per-drone sysid/home), preflight.
4. INET network: NED, `LivePositionMobility`, `HdsimGateway`, `SniffTap`, real-time + emulation config.
5. Responder for genuine drones from the mirror; honeydrone state from its body.
6. Validation scripts V1–V5 and report section.
7. Dashboard: link quality and hop paths on the map, sniffed real frames in the attacker shell.

## 10. Risks (stated, not used to cut scope)

- Schedule: 18 days to the 2027-01-04 upload. Units 1–5 are the critical path.
- WSL TAP + INET emulation under a custom kernel: proven once on this PC (Digital_tiwn_by_omnet); preflight catches
  regressions.
- GPU contention in real time: one run at a time; Ollama durations logged.

## 11. Open questions for 민성

- Q1 (answered 12/17: yes). May a honeydrone's controller change its own SITL body to keep a reply true (Section 4, item 6)?
  Recommended: yes, logged as a defence action.
- Q2 (answered 12/17: yes). Keep ArduCopter 4.4.4 from DVD (recommended: yes, pinned by digest, cited as DVD's firmware).
