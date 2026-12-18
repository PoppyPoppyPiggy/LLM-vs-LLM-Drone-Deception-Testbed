#!/usr/bin/env python3
"""V1 network validation (spec section 6): one-way delay of MAVLink-sized UDP datagrams between two hosts.

  echo.py recv PORT OUT.json            receiver: records one-way delay of every datagram, echoes it back
  echo.py send DST PORT SIZE N GAP_S    sender: N datagrams of SIZE payload bytes, one every GAP_S seconds
  echo.py poisson DST PORT SIZE RATE DURATION SEED OUT.json   background load, Poisson arrivals at RATE /s
  echo.py sink PORT OUT.json            drains the background load (no echo), counts it

Both ends run on the same machine (two network namespaces, one hwsim radio each), so CLOCK_MONOTONIC is one clock
and receive time minus send time is the true one-way delay; no clock sync is involved. Never sends anything but
its own sized test datagrams between the two namespaces.
"""
import json
import socket
import struct
import sys
import time

HDR = struct.Struct("!IIq")   # magic, sequence, send time (CLOCK_MONOTONIC ns)
MAGIC = 0x56315631            # "V1V1"


def recv(port: int, out: str, idle_s: float = 15.0) -> None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", port))
    s.settimeout(idle_s)
    rows = []
    try:
        while True:
            data, peer = s.recvfrom(65535)
            t = time.monotonic_ns()
            if len(data) < HDR.size:
                continue
            magic, seq, t0 = HDR.unpack_from(data)
            if magic != MAGIC:
                continue
            rows.append({"seq": seq, "size": len(data), "one_way_s": (t - t0) / 1e9})
            s.sendto(data, peer)
    except socket.timeout:
        pass
    with open(out, "w") as f:
        json.dump(rows, f)


def send(dst: str, port: int, size: int, n: int, gap: float) -> None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(0.001)
    pad = b"\0" * max(0, size - HDR.size)
    nxt = time.monotonic()
    errors = 0
    for seq in range(n):
        try:
            s.sendto(HDR.pack(MAGIC, seq, time.monotonic_ns()) + pad, (dst, port))
        except OSError:
            errors += 1                  # e.g. neighbour unreachable: counted, the schedule continues
        nxt += gap
        while time.monotonic() < nxt:
            try:
                s.recv(65535)            # drain the echoes (RTT is measured by ping; echoes keep traffic two-way)
            except (socket.timeout, OSError):
                pass
    print(f"echo.py send: {n} scheduled, {errors} send errors", file=sys.stderr)


def poisson(dst: str, port: int, size: int, rate: float, duration: float, seed: int, out: str) -> None:
    """Background load: Poisson arrivals (exponential gaps, mean 1/rate) of SIZE-byte datagrams for DURATION s."""
    import random
    import signal
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))      # the run script stops it when its block ends
    rng = random.Random(seed)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    data = b"\0" * size
    t0 = time.monotonic()
    nxt, sent, late = t0, 0, 0.0
    while not stop:
        nxt += rng.expovariate(rate)
        if nxt - t0 >= duration:
            break
        while True:
            d = nxt - time.monotonic()
            if d <= 0:
                late = max(late, -d)
                break
            if d > 0.002:
                time.sleep(d - 0.001)
        try:
            s.sendto(data, (dst, port))
            sent += 1
        except OSError:
            pass
    with open(out, "w") as f:
        json.dump({"sent": sent, "rate": rate, "elapsed_s": time.monotonic() - t0, "size": size,
                   "max_late_s": late}, f)


def sink(port: int, out: str, idle_s: float = 15.0) -> None:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", port))
    s.settimeout(idle_s)
    n = 0
    try:
        while True:
            s.recv(65535)
            n += 1
    except socket.timeout:
        pass
    with open(out, "w") as f:
        json.dump({"received": n}, f)


if __name__ == "__main__":
    if sys.argv[1] == "recv":
        recv(int(sys.argv[2]), sys.argv[3])
    elif sys.argv[1] == "send":
        send(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5]), float(sys.argv[6]))
    elif sys.argv[1] == "poisson":
        poisson(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), float(sys.argv[5]), float(sys.argv[6]),
                int(sys.argv[7]), sys.argv[8])
    elif sys.argv[1] == "sink":
        sink(int(sys.argv[2]), sys.argv[3])
    else:
        raise SystemExit(__doc__)
