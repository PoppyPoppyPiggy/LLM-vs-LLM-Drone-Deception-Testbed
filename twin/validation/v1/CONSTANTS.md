# V1 / V1b constants and their sources

Every number the V1 (mesh radio) and V1b (SiK telemetry radio) validations use. Each one is cited to
literature, a standard, or a source line, or it was measured in the twin's own episodes. Numbers that are design
choices with no outside source are marked **design** and given a reason. All of them were fixed before any
comparison was run.

## V1: mesh radio, INET vs mac80211_hwsim + wmediumd

| Constant | Value | Source |
|---|---|---|
| Band, channel, power | 802.11a, ch 48 (5240 MHz), 20 dBm | Yanmaz, Kuschnig, Bettstetter, "Achieving air-ground communications in 802.11 networks with three-dimensional aerial mobility", IEEE INFOCOM 2013, doi:10.1109/INFCOM.2013.6566747 (UAV 802.11a measurements; spec 4a item 4) |
| Path loss | log-distance, PL(1 m) = 46.4 dB, alpha = 2.03 | Yanmaz et al. 2013 (as above) |
| Fading | off (Nakagami shape 0) | wmediumd 717e5d7 has no fading model: both sides get the same deterministic channel |
| wmediumd xg | 6.31 dB | wmediumd config.c:140 fixes PL0 = free space at 2.412 GHz = 40.09 dB; 40.09 + 6.31 = 46.4 dB |
| Noise floor | -91 dBm | kTB = -174 dBm/Hz + 10 log10(20 MHz) = -101 dBm, plus noise figure 10 dB from IEEE 802.11-99/023 (M. Morikura, "Comments on P802.11a draft", Jan 1999, slides 3 and 5: "Assumed noise figure = 10 dB"); wmediumd uses NOISE -91 too |
| Receiver sensitivity | -82 dBm at 6 Mbit/s | IEEE Std 802.11a-1999, receiver minimum input sensitivity at 6 Mbit/s (10 % PER, 1000 B PSDU). The draft value was -84 dBm and 802.11-99/023 proposed -83 dBm (required power -88 dBm plus 5 dB margin). **The table number in the final standard is unverified.** |
| Bit rate | 6 Mbit/s fixed | the twin's mesh radio (radio.ini); lowest 802.11a rate, so no rate adaptation on either side |
| OFDM timings | slot 9 us, SIFS 16 us, DIFS = SIFS + 2 slots = 34 us; preamble 16 us + SIGNAL 4 us; 4 us symbols, 24 data bits/symbol at 6 Mbit/s; 16 service + 6 tail bits | IEEE Std 802.11-2007 clause 17 (DIFS: Eq. 9-3; duration: Eq. 17-11). In code: INET 4.5.4 Ieee80211OfdmMode.cc:109-124, Ieee80211OfdmMode.h:27-29, 73-75, 100, Ieee80211OfdmMode.cc:226, Dcaf.cc:63-66; wmediumd wmediumd.c:69, 374-376 |
| ACK frame | 14 B, 44 us at 6 Mbit/s | IEEE 802.11 ACK = 2 FC + 2 duration + 6 RA + 4 FCS; INET Ieee80211Frame_m.h:94 (LENGTH_ACK 112 b) |
| MAC frame overhead of a UDP datagram | 64 B: 24 MAC header + 8 LLC/SNAP + 20 IPv4 + 8 UDP + 4 FCS | IEEE 802.11 data frame header (24 B, non-QoS); RFC 1042 (SNAP); RFC 791; RFC 768. **Open check:** mac80211 IBSS may send a 26 B QoS header; read the hwsim pcaps before comparing |
| Distances a to b | 15, 26, 58, 109, 201, 289 m | **measured**: p5, p25, p50, p75, p95 and maximum of every mesh pair distance in smoke_twin7, 8b and 9 (drone-drone pairs from the SITL DataFlash POS records of all 9 drones at 1 Hz, plus attacker-drone pairs from the twin's attacker position rule, hdsim/twin/live.py attacker_position). Drone-drone p50 42.4 m; attacker-drone p50 152.1 m; combined p50 57.6 m. **The analysis scripts are not yet in the repository.** |
| Probe frame sizes | MAC frames of 109 B and 149 B (UDP payload 45 and 85 B; ping payload 45 B) | **measured**: p50 and p95 of the 501 attacker exchange frames (105 MAVLink, 58 radio exchanges) in the valid twin smokes, sized with hdsim protocol.mavlink_frames / wire_bytes |
| Samples per kind | n = 1000 at 10 Hz | two-sample Kolmogorov-Smirnov critical value c(alpha) sqrt((n+m)/(nm)) with c(0.05) = 1.358 (Smirnov 1948): 0.061 at n = m = 1000, below the rule's 0.1. At n = 300 it is 0.111, so a KS of 0.1 could not be told from noise. The 10 Hz rate is **design**: 100 ms gaps are far longer than any one-hop delay, so successive probes do not queue behind each other |
| Background frame | 72 B MAC frame (8 B UDP payload) | **measured**: mean MAC frame of the swarm mesh in smoke_twin9 (900 frames, 65,096 B) |
| Background senders | 8 senders, receiver b at fc4's slot; senders at (forward, left) m: (-20.6, 1.1), (-19.4, -11.0), (20.0, -1.1), (-59.8, -20.0), (-39.4, -9.3), (59.8, 20.0), (40.0, 9.8), (19.0, 10.1); b at (0.5, 0.0) | **measured**: median formation offsets of fc1..fc9 on smoke_twin9's straight legs (DataFlash POS) |
| Load levels | channel occupancy U = 15, 57, 92 % | Jardosh, Ramachandran, Almeroth, Belding-Royer, "Understanding congestion in IEEE 802.11b wireless networks", IMC 2005, section 5.3: uncongested < 30 %, moderately congested 30-84 %, highly congested > 84 % (throughput peaks at 84 %). The levels are the three class midpoints (the high class taken as 84-100 %) |
| Offered rate per level | lambda = U / 214 us in total, lambda / 8 per sender: 87.617, 332.944, 537.383 frames/s per sender | Jardosh et al. 2005 Eq. 2, 5 and 8 (busy time per frame = DIFS + DATA + SIFS + ACK, backoff not counted), with the 802.11a timings above: 34 + 120 + 16 + 44 = 214 us for a 72 B frame |
| Arrival process | Poisson, one independent stream per sender | **design**: independent drones, no shared clock |
| Sender start (INET) | uniform 0.5-1.5 s | **design**: equal starts make the 8 ARP requests and their 1 s retries collide for 3 s (seen in the first occupancy run); probes start at 5 s, after ARP |
| Occupancy check tolerance | measured occupancy within 2 points of the target | **design**, fixed before the check; the 1 s periods of the measured runs spread by about +-2 to 3 points (occ57: 54.2-59.3 %) |
| Occupancy measure | busy time of the frames b's radio decodes or sends, by Jardosh et al. Eq. 2-8, over 20 s of steady load | Jardosh et al. 2005 section 5.1 (sniffer-based: frames lost to collisions are not decoded, so they are not counted); inet/occupancy.py |
| V1 pass rule | PER within 0.05 at every distance; under load, one-way delay KS < 0.1 and median within 10 % | **design**: spec section 6, fixed in d22d19f before any comparison |

### INET occupancy check (2026-12-21 02:10, `[Config Occupancy]`, 8 senders, 20 s of steady load)

| Level | Target | Measured at b (sniffer) | All transmissions, collided included | Result |
|---|---|---|---|---|
| occ15 | 15 % | 14.93 % (1 s periods 13.7-16.3) | 14.95 % | pass |
| occ57 | 57 % | 57.18 % (54.2-59.3) | 59.36 % | pass |
| occ92 | offered 92 % | **decoded busy time 82.76 %** (82.1-83.4) | 103.04 % | **not reached in decoded terms** |

At the 92 % offer, INET's DCF loses about a fifth of the airtime to collisions among the 8 senders. The offered
load stays as pre-registered (lambda = 0.92 / 214 us); nothing was tuned. The decoded measure undercounts busy time
under collisions: a sniffer sees only frames it can decode, so the air that collided frames occupied is not
counted. In decoded terms the > 84 % class is therefore not reached (82.76 %); counting every transmission gives
103 %, which double-counts overlaps. The hwsim run is measured with the same occupancy.py method (decoded busy time
at b) at the same offered load, so both sides are compared at the same offer. wmediumd models no collisions, so its
decoded busy time will be higher; that difference is a result of V1, not a fault of either side.

## V1b: SiK telemetry radio, twin vs firmware reference

| Constant | Value | Source |
|---|---|---|
| Firmware | ArduPilot SiK master dc90d9d | Firmware/radio/{tdm.c, packet.c, serial.c, radio_443x.c, parameters.c} |
| Air rate, serial | 64 kbit/s; 57600 8N1 = 5760 B/s | parameters.c:58-59; the twin's radio.ini |
| ticks_per_byte | 9 (16 us ticks) | tdm.c:297, 1179-1180 |
| packet_latency | 157 ticks (16-nibble preamble) | tdm.c:1187, 1236; radio_443x.c:857 |
| max data packet | 250 B | tdm.c:1198 |
| silence period, window, round | 260 ticks, 7140 ticks, 236.8 ms | tdm.c:1202, 1205, 394-421 |
| too-big frames | sent as raw runs | packet.c:143, 324-331 |
| Probe frames | 37 B (PARAM_VALUE: 25 B payload + 12) and 280 B (signed, 255 B payload + 12 + 13 signature) | MAVLink v2 common.xml; the largest MAVLink v2 frame |
| Probe gaps | uniform 0.5-1.5 s, n = 1000 (twin), 20000 (reference) | **design**: mean 1 s, much longer than a 236.8 ms TDM round, so probes do not queue behind each other; n as for V1 |
| Telemetry load | fc1's measured stream from smoke_twin9, replayed: 85,351 datagrams, 71.1/s, 2543 B/s (7 of 85,358 reconstructions dropped as not a MAVLink v2 frame size) | **measured**: TwinSikMac serialInQueued (TwinSikMac.cc:358) and airtime (:647) vectors; v1b/telemetry_trace.py |
| Saturated window | 37 B frames at the serial rate from 1 s; 0.5 s warm-up, then 7.0 s (about 1090 frames at the steady 155.7 frames/s) | **design**: the warm-up covers two TDM rounds (0.47 s) |
| Serial input | bytes reach the radio at the line rate; a MAVLink frame can be sent once its own last byte has arrived, other bytes (raw runs, including frames too big to frame) as they arrive, a lone STX waits | packet.c:127-160, 308-368; TwinSikMac.cc splitUnits / nextPacket (until 2026-12-21 the twin held a whole datagram until its last byte, which delayed 280 B frames by about 45 ms) |
| Throughput check | twin within 10 % of the reference | **design** (spec section 6). It checks only the serial-rate model: the serial line's 5760 B/s is below the reference's air capacity of 6723 B/s, so the air side never limits it |

An earlier check the same day (81.05 % at 92 %) is void: "**.mobility" in omnetpp.ini also matched each radio's
antenna.mobility submodule, which then took a random position, so every run had the same random geometry. The
patterns are host level ("*.*.mobility") since then; the idle runs now show the propagation delay growing with
distance (0.05 us at 15 m to 0.96 us at 289 m).

### V1b result (2026-12-21 02:11, twin with streamed serial input, host-level mobility)

| Frame | n twin / reference | KS | Median twin / reference | Result |
|---|---|---|---|---|
| 37 B | 1000 / 20000 | 0.031 | 94.3 / 94.6 ms (0.3 %) | pass |
| 280 B | 1000 / 20000 | 0.053 | 138.9 / 141.6 ms (1.9 %) | pass |
| Throughput | | | 5756.1 / 5756.1 B/s (0.0 %) | pass |

Before the serial input fix, 280 B failed (KS 0.474; median 185.9 vs 141.6 ms): the twin sent a too-big frame only
after its whole datagram had crossed the serial line, while packet.c:324-331 and 363-368 send its bytes raw as they
arrive. The reference was not changed. The V1b ini had the same "**.mobility" antenna problem (a and b were not 100 m
apart); fixed in the same commit.