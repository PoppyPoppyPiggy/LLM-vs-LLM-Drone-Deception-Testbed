#!/usr/bin/env python3
"""Extracts one drone's measured telemetry stream (the datagrams its host wrote to its SiK radio's serial port) from
a twin episode's OMNeT++ vectors, for V1b's "latency under real telemetry load".

TwinSikMac records serialInQueued (bytes queued, TwinSikMac.cc:358) once per datagram it accepts, and airtime once
per packet it sends (TwinSikMac.cc:647). Each datagram's size is therefore
    n_i = q_i - q_(i-1) + data bytes sent between the two enqueues,
with a packet's bytes = airtime / 125 us - 17 (64 kbit/s; preamble 8, sync 2, header 2, length 1, trailer 2, CRC 2,
radio_443x.c:838-859) and packets of at most 4 payload bytes taken as statistics or yield packets (tdm.c:940-998),
not queue data. Datagrams whose reconstructed size is not a MAVLink v2 frame (12..267 B, or 280 signed) are dropped
and counted. Output: one "gap_s size" line per datagram (gap = time since the previous kept datagram).

  python3 telemetry_trace.py <episode .vec without suffix> <module, e.g. fc1> <wlan index> <out.txt>
"""
import re
import sys


def main(base: str, node: str, wlan: int, out: str) -> None:
    want = {}
    for line in open(base + ".vci"):
        m = re.match(r"vector (\d+) \S+?\.(\S+)\.wlan\[(\d+)\]\.mac (serialInQueued|airtime) ", line)
        if m and m.group(2) == node and int(m.group(3)) == wlan:
            want[m.group(1)] = m.group(4)
    q, air = [], []
    with open(base + ".vec") as f:
        for line in f:
            p = line.split()
            if p and p[0] in want:
                t, v = float(p[2]), float(p[3])
                (q if want[p[0]] == "serialInQueued" else air).append((t, v))
    q.sort()
    starts = sorted((t - a, round(a / 125e-6) - 17) for t, a in air)
    j, kept, dropped, last_t = 0, [], 0, None
    for (t0, q0), (t1, q1) in zip(q, q[1:]):
        while j < len(starts) and starts[j][0] <= t0:
            j += 1
        k, sent = j, 0
        while k < len(starts) and starts[k][0] <= t1:
            if starts[k][1] > 4:
                sent += starts[k][1]
            k += 1
        n = int(round(q1 - q0 + sent))
        if not (12 <= n <= 267 or n == 280):
            dropped += 1
            continue
        kept.append((0.0 if last_t is None else t1 - last_t, n))
        last_t = t1
    with open(out, "w") as g:
        g.write(f"# {node} wlan[{wlan}] from {base}: {len(kept)} datagrams kept, {dropped} dropped\n")
        for gap, n in kept:
            g.write(f"{gap:.9f} {n}\n")
    span = sum(x for x, _ in kept)
    print(f"{len(kept)} kept, {dropped} dropped, span {span:.1f} s, {len(kept) / span:.2f} datagrams/s, "
          f"{sum(n for _, n in kept) / span:.1f} B/s")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4])
