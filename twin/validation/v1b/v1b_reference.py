#!/usr/bin/env python3
"""V1b reference: one-way latency and saturated throughput of a SiK link, computed from the firmware's rules.

An event model of one SiK pair written from the firmware source, independent of the twin's TwinSikMac code:
ArduPilot SiK master dc90d9d, Firmware/radio/{tdm.c, packet.c, serial.c, radio_443x.c, parameters.c}, at the
twin's settings (radio.ini). Radio A sends; its host writes MAVLink v2 frames to A's serial port; radio B's host
receives them. B's host sends nothing. The channel is perfect (no loss), the radios are in TDM sync and on the
same channel (the twin's assumptions too). Output JSON: {"latency_s": {"37": [...], "280": [...]},
"throughput_Bps": x, "capacity_Bps": y, "constants": {...}}.

Latency is measured under real telemetry load, as the twin's Load37/Load280 runs: probe frames of 37 or 280 B with
gaps uniform 0.5-1.5 s, while A's host also writes fc1's measured telemetry stream from smoke_twin9
(telemetry_fc1_smoke9.txt: gap and size of every datagram, replayed from 0.5 s, wrapping at its end). Throughput:
37 B frames at the serial line rate from 1 s, 0.5 s warm-up, then 7.0 s measured (as the twin's Saturated run).

Constants (each with its source):
  air rate 64 kbit/s, serial 57600 8N1 ......... parameters.c:58-59; radio.ini (AIR_SPEED 64, SERIAL_SPEED 57)
  ticks of 16 us ............................... tdm.c:297 (timer2 tick)
  ticks_per_byte = (8 + 8e6/(air*1000))/16 + 1 = 9            tdm.c:1179-1180
  packet_latency = (8 + 10/2)*9 + 13 = 130, then +((16-10)/2)*9 = 157 for a 16-nibble preamble
                                                tdm.c:1187, 1236; radio_443x.c:857 (preamble_length 16)
  max_data_packet_length = 252 - 2 = 250 ...... tdm.c:1198 (MAX_PACKET_LENGTH 252, 2-byte trailer, ECC off)
  silence_period = 2*packet_latency(130) = 260  tdm.c:1202
  tx_window_width = 3*(130 + 250*9) = 7140 ..... tdm.c:1205 (0.4 s cap tdm.c:1217 and MAX_WINDOW 131 ms
                                                 tdm.c:1222 do not bind)
  a round = 2*(7140 + 260) ticks = 236.8 ms .... tdm.c:394-421 (TRANSMIT, SILENCE1, RECEIVE, SILENCE2)
  max_xmit = min(250, min(255, (remaining - packet_latency)/9) - 3), nothing if (remaining-157)/9 < 18
                                                tdm.c:871-904 (PACKET_OVERHEAD = trailer + 16, tdm.c:157)
  bytes on air per packet: 8 preamble + 2 sync + 2 header + 1 length + payload + 2 trailer + 2 CRC, at 125 us
                                                radio_443x.c:838-859 (the twin's radio.ini uses the same)
  after a packet, transmit_wait = packet_latency counts from the call, overlapping the (blocking) send
                                                tdm.c:1003, 1012; tdm_state_update tdm.c:387-391
  a radio with nothing to send in its own window sends a statistics packet if due (every 0.5 s, link_update
  tdm.c:568, 803), else a zero-length packet and gives up the window (transmit_yield) ........ tdm.c:940-998
  the other radio, on receiving that zero-length packet in its RECEIVE state, may transmit ("bonus") for the
  sender's remaining window = trailer.window = remaining - flight_time_estimate(len + 2) ........ tdm.c:325-358,
  965, 300; a bonus radio with nothing to send answers with its own zero-length packet and is done (tdm.c:997)
  framing: complete MAVLink frames only, as many whole frames as fit max_xmit (packet.c:127-160, 288-361); a
  frame whose payload length byte is >= 255-25 or with length+25 > mav_max_xmit (250) is "too big": its bytes go
  as a raw run, whatever has arrived, up to max_xmit (packet.c:324-331, 363-368); a lone STX waits (316-319)
  serial: bytes reach the radio at 5760 B/s; received bytes leave at 5760 B/s (serial.c; 8N1)
"""
import argparse
import json
import os
import random

TICK = 16e-6
AIR_BYTE = 8 / 64000.0                    # s per byte on air
SER_BYTE = 10 / 57600.0                   # s per byte on the serial line (8N1)
TPB = (8 + 8000000 // (64 * 1000)) // 16 + 1          # 9
LAT0 = (8 + 10 // 2) * TPB + 13                        # 130
PKT_LAT = LAT0 + ((16 - 10) // 2) * TPB                # 157
MAXLEN = 252 - 2                                       # 250
SILENCE = 2 * LAT0                                     # 260
WINDOW = 3 * (LAT0 + MAXLEN * TPB)                     # 7140
ROUND = 2 * (WINDOW + SILENCE)                         # 14800 ticks
STATS_PERIOD = 32768                                   # link_update, tdm.c:803
STATS_LEN = 4                                          # struct statistics
PHY_OVERHEAD = 8 + 2 + 2 + 1 + 2 + 2                   # preamble, sync, header, length, trailer, CRC


def air_s(payload: int) -> float:
    return (payload + PHY_OVERHEAD) * AIR_BYTE


def max_xmit(remaining_ticks: float) -> int:
    td = int((remaining_ticks - PKT_LAT) // TPB) if remaining_ticks >= PKT_LAT else -1
    if td < 0:
        return 0
    td = min(td, 255)
    if td < 2 + 16:
        return 0
    return min(td - 3, MAXLEN)


def frame_bytes(size: int):
    """A MAVLink v2 frame of `size` bytes; 280 = signed, payload 255 (the twin's V1b app sends the same)."""
    if size == 280:
        return 255, True
    return size - 12, False


class Sender:
    """Radio A's serial input: frames in order, each with its bytes' arrival times."""

    def __init__(self):
        self.frames = []          # [t0, size, sent_bytes, framed]
        self.head = 0

    def add(self, t0: float, size: int):
        plen, signed = frame_bytes(size)
        framed = not (plen >= 255 - (12 + (13 if signed else 0)) or plen + 25 > MAXLEN)   # packet.c:143, 324-325
        self.frames.append([t0, size, 0, framed])

    def take(self, now: float, mx: int):
        """Bytes packet_get_next would put in a packet now: list of (frame index, bytes)."""
        out, room = [], mx
        while self.head < len(self.frames) and self.frames[self.head][2] >= self.frames[self.head][1]:
            self.head += 1
        for i in range(self.head, len(self.frames)):
            t0, size, sent, framed = self.frames[i]
            if sent >= size:
                continue
            arrived = min(size, int((now - t0) / SER_BYTE + 1e-9))
            if framed:
                if arrived < size or size > room:
                    break                       # incomplete frame waits; a frame that does not fit waits
                out.append((i, size)); room -= size
                continue
            avail = arrived - sent
            if sent == 0 and avail == 1 and not out:
                break                           # a lone STX waits for the length byte (packet.c:311-319)
            n = min(avail, room)
            if n <= 0:
                break
            if out and sent == 0:
                break                           # a new frame start ends the run already gathered (packet.c:344-350)
            out.append((i, n)); room -= n
            if sent + n < size:
                break
        return out


def simulate(arrivals, sizes, t_end: float, seed: int):
    rng = random.Random(seed)
    snd = Sender()
    k = 0
    deliveries = {}                             # frame index -> time its last byte left B's serial port
    ser_out_free = 0.0
    delivered_bytes = []                        # (time, bytes) at B's serial output
    statsA = rng.uniform(0, STATS_PERIOD) * TICK
    statsB = rng.uniform(0, STATS_PERIOD) * TICK
    pendA = pendB = False

    def admit(upto: float):
        nonlocal k
        while k < len(arrivals) and arrivals[k] <= upto:
            snd.add(arrivals[k], sizes[k]); k += 1

    def due(now: float, which: str):
        nonlocal statsA, statsB, pendA, pendB
        if which == "A":
            while statsA <= now:
                pendA = True; statsA += STATS_PERIOD * TICK
            return pendA
        while statsB <= now:
            pendB = True; statsB += STATS_PERIOD * TICK
        return pendB

    def send_data(now: float, items):
        nonlocal ser_out_free
        n = sum(b for _, b in items)
        rx_end = now + air_s(n)
        for i, b in items:
            snd.frames[i][2] += b
            ser_out_free = max(ser_out_free, rx_end) + b * SER_BYTE
            delivered_bytes.append((ser_out_free, b, rx_end))
            if snd.frames[i][2] >= snd.frames[i][1]:
                deliveries[i] = ser_out_free
        return rx_end

    def burst(t: float, end: float, own: bool):
        """A transmits from t until its (own or bonus) window ends or it has nothing left."""
        nonlocal pendA
        while True:
            rem = (end - t) / TICK
            mx = max_xmit(rem)
            if mx == 0:
                return
            admit(t)
            items = snd.take(t, mx)
            if items:
                rx_end = send_data(t, items)
                t = max(rx_end, t + PKT_LAT * TICK)
                continue
            if own and due(t, "A") and mx >= STATS_LEN:
                pendA = False
                t = max(t + air_s(STATS_LEN), t + PKT_LAT * TICK)
                continue
            return                               # zero-length packet: window given up

    r = 0
    while r * ROUND * TICK < t_end:
        base = r * ROUND * TICK
        burst(base, base + WINDOW * TICK, own=True)                     # A's window
        tb = base + (WINDOW + SILENCE) * TICK                           # B's window
        ty = tb
        if due(tb, "B"):
            pendB = False
            ty = tb + max(air_s(STATS_LEN), PKT_LAT * TICK)              # B's statistics packet, then its yield
        b_rem = WINDOW - (ty - tb) / TICK                               # B's remaining ticks as it sends the yield
        granted = b_rem - (PKT_LAT + 2 * TPB)                           # trailer.window (tdm.c:965)
        t_bonus = ty + air_s(0)
        if granted > 0:
            burst(t_bonus, t_bonus + granted * TICK, own=False)
        r += 1
    return deliveries, delivered_bytes


def read_trace(path: str):
    out = []
    for line in open(path):
        if line.strip() and not line.startswith("#"):
            g, n = line.split()
            out.append((float(g), int(n)))
    return out


def telemetry(trace, t0: float, t_end: float):
    """Arrival times and sizes of the replayed stream, as V1bMavApp sends it (wraps with the second gap)."""
    t, i, arr, siz = t0, 0, [], []
    while t < t_end:
        arr.append(t); siz.append(trace[i][1])
        i = (i + 1) % len(trace)
        t += trace[1][0] if i == 0 else trace[i][0]
    return arr, siz


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20000, help="probe frames per size for the latency reference")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--trace", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                    "telemetry_fc1_smoke9.txt"))
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    trace = read_trace(a.trace)
    res = {"latency_s": {}, "constants": {"ticks_per_byte": TPB, "packet_latency": PKT_LAT, "silence": SILENCE,
                                          "window": WINDOW, "round_s": ROUND * TICK, "max_data": MAXLEN}}
    for size in (37, 280):
        # probes: gaps uniform 0.5-1.5 s from 1 s (the twin's Load runs), merged with the telemetry stream
        t, probes = 1.0, []
        for _ in range(a.n):
            probes.append(t); t += rng.uniform(0.5, 1.5)
        tarr, tsiz = telemetry(trace, 0.5, t + 1.0)
        ev = sorted([(x, size, k) for k, x in enumerate(probes)] + [(x, n, -1) for x, n in zip(tarr, tsiz)])
        dl, _ = simulate([e[0] for e in ev], [e[1] for e in ev], t + 3.0, a.seed + size)
        res["latency_s"][str(size)] = [dl[i] - e[0] for i, e in enumerate(ev) if e[2] >= 0 and i in dl]
        res.setdefault("probes_sent", {})[str(size)] = a.n
    res["telemetry_trace"] = {"file": os.path.basename(a.trace), "datagrams": len(trace)}
    # saturated: 37-byte frames offered back to back at the serial line rate from 1 s; throughput over 1.5-8.5 s
    gap = 37 * SER_BYTE
    arr = [1.0 + i * gap for i in range(int(7.5 / gap))]
    _, dbytes = simulate(arr, [37] * len(arr), 9.5, a.seed)
    res["throughput_Bps"] = sum(b for t, b, _ in dbytes if 1.5 <= t < 8.5) / 7.0
    res["serial_limit_Bps"] = 1 / SER_BYTE
    # air capacity: frames all waiting from t = 1 s (no serial input limit), bytes counted as they arrive over air
    arr = [1.0] * 15000
    _, dbytes = simulate(arr, [37] * len(arr), 40.0, a.seed)
    res["capacity_Bps"] = sum(b for _, b, t in dbytes if 11.0 <= t < 31.0) / 20.0
    json.dump(res, open(a.out, "w"))
    for s, v in res["latency_s"].items():
        print(f"reference {s} B: n={len(v)}")
    print("throughput (serial-limited) B/s", round(res["throughput_Bps"], 1), "| air capacity B/s",
          round(res["capacity_Bps"], 1), "| serial limit", round(res["serial_limit_Bps"], 1))


if __name__ == "__main__":
    main()
