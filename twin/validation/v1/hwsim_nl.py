#!/usr/bin/env python3
"""Creates mac80211_hwsim radios over generic netlink and holds them; they disappear when this process exits.

  hwsim_nl.py hold N ALPHA2 PREFIX     create radios PREFIX0..PREFIX{N-1} with a regulatory hint ALPHA2, print
                                       their names, then wait for SIGTERM/SIGINT (root: CAP_NET_ADMIN)

No module reload: other users' radios (if any) are never touched, and HWSIM_ATTR_DESTROY_RADIO_ON_CLOSE removes
ours even if the script dies. Attribute and command numbers: wmediumd.h (bcopeland 717e5d7) and Linux v6.6
drivers/net/wireless/virtual/mac80211_hwsim.c hwsim_new_radio_nl (lines 5840-5990).
"""
import os
import signal
import socket
import struct
import sys

NETLINK_GENERIC = 16
GENL_ID_CTRL, CTRL_CMD_GETFAMILY, CTRL_ATTR_FAMILY_ID, CTRL_ATTR_FAMILY_NAME = 0x10, 3, 1, 2
NLM_F_REQUEST, NLM_F_ACK = 1, 4
NLMSG_ERROR = 2
HWSIM_CMD_NEW_RADIO = 4
HWSIM_ATTR_CHANNELS, HWSIM_ATTR_REG_HINT_ALPHA2 = 9, 11
HWSIM_ATTR_DESTROY_RADIO_ON_CLOSE, HWSIM_ATTR_RADIO_NAME = 16, 17


def _attr(t: int, data: bytes) -> bytes:
    a = struct.pack("HH", 4 + len(data), t) + data
    return a + b"\0" * (-len(a) % 4)


def _attrs(buf: bytes):
    i = 0
    while i + 4 <= len(buf):
        n, t = struct.unpack_from("HH", buf, i)
        if n < 4:
            break
        yield t & 0x3FFF, buf[i + 4:i + n]
        i += (n + 3) & ~3


class Genl:
    def __init__(self):
        self.s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, NETLINK_GENERIC)
        self.s.bind((0, 0))
        self.seq = 0

    def request(self, family: int, cmd: int, attrs: bytes, flags: int = NLM_F_REQUEST | NLM_F_ACK):
        self.seq += 1
        body = struct.pack("BBH", cmd, 1, 0) + attrs
        self.s.send(struct.pack("IHHII", 16 + len(body), family, flags, self.seq, 0) + body)
        out = []
        while True:
            data = self.s.recv(65536)
            i = 0
            while i < len(data):
                n, typ, _, seq, _ = struct.unpack_from("IHHII", data, i)
                payload = data[i + 16:i + n]
                i += (n + 3) & ~3
                if typ == NLMSG_ERROR:
                    err = struct.unpack_from("i", payload)[0]
                    if err < 0:
                        raise OSError(-err, os.strerror(-err))
                    return out, err
                out.append(payload[4:])

    def family(self, name: str) -> int:
        msgs, _ = self.request(GENL_ID_CTRL, CTRL_CMD_GETFAMILY, _attr(CTRL_ATTR_FAMILY_NAME, name.encode() + b"\0"))
        for m in msgs:
            for t, v in _attrs(m):
                if t == CTRL_ATTR_FAMILY_ID:
                    return struct.unpack("H", v[:2])[0]
        raise OSError("generic netlink family %s not found (is mac80211_hwsim loaded?)" % name)


def hold(n: int, alpha2: str, prefix: str) -> None:
    g = Genl()
    fam = g.family("MAC80211_HWSIM")
    for i in range(n):
        attrs = (_attr(HWSIM_ATTR_CHANNELS, struct.pack("I", 1)) +
                 _attr(HWSIM_ATTR_REG_HINT_ALPHA2, alpha2.encode()[:2]) +
                 _attr(HWSIM_ATTR_DESTROY_RADIO_ON_CLOSE, b"") +
                 _attr(HWSIM_ATTR_RADIO_NAME, f"{prefix}{i}".encode()))
        _, idx = g.request(fam, HWSIM_CMD_NEW_RADIO, attrs)
        print(f"{prefix}{i} radio_id={idx}", flush=True)
    stop = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.append(1))
    while not stop:
        signal.pause()
    # closing the socket (process exit) destroys the radios (DESTROY_RADIO_ON_CLOSE)


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "hold":
        hold(int(sys.argv[2]), sys.argv[3], sys.argv[4])
    else:
        raise SystemExit(__doc__)
