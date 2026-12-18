#!/usr/bin/env python3
"""V1 network validation (spec section 6): one-way delay of MAVLink-sized UDP datagrams between two hosts.

  echo.py recv PORT OUT.json            receiver: records one-way delay of every datagram, echoes it back
  echo.py send DST PORT SIZE N GAP_S    sender: N datagrams of SIZE payload bytes, one every GAP_S seconds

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
    for seq in range(n):
        s.sendto(HDR.pack(MAGIC, seq, time.monotonic_ns()) + pad, (dst, port))
        nxt += gap
        while time.monotonic() < nxt:
            try:
                s.recv(65535)            # drain the echoes (RTT is measured by ping; echoes keep traffic two-way)
            except socket.timeout:
                pass


if __name__ == "__main__":
    if sys.argv[1] == "recv":
        recv(int(sys.argv[2]), sys.argv[3])
    elif sys.argv[1] == "send":
        send(sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5]), float(sys.argv[6]))
    else:
        raise SystemExit(__doc__)
