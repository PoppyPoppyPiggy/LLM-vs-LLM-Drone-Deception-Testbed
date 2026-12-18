"""V1: INET vs mac80211_hwsim, per distance and traffic kind, with hdsim.eval.twin_validation.v1_network.

  python3 compare.py ~/twin_sik_runs/v1_inet ~/twin_sik_runs/v1_hwsim [HDSIM_DIR] > v1.json
"""
import glob
import json
import os
import re
import struct
import sys

KINDS = ("ping_rtt_s", "udp37_one_way_s", "udp280_one_way_s")
_RTT = re.compile(r"icmp_seq=(\d+) .*time=([\d.]+) ms")


def _pcap(path: str):
    """{seq: kernel timestamp (s)} of echo.py datagrams in a nanosecond pcap of an Ethernet-framed interface."""
    out = {}
    with open(path, "rb") as f:
        hdr = f.read(24)
        if len(hdr) < 24:
            return out
        magic = struct.unpack("<I", hdr[:4])[0]
        end, scale = ("<", 1e-9) if magic == 0xA1B23C4D else (">", 1e-9) if magic == 0x4D3CB2A1 else ("<", 1e-6)
        while True:
            rec = f.read(16)
            if len(rec) < 16:
                return out
            sec, frac, incl, _ = struct.unpack(end + "IIII", rec)
            data = f.read(incl)
            if len(data) < 14 + 20 + 8 + 16 or data[12:14] != b"\x08\x00":
                continue
            ihl = (data[14] & 0x0F) * 4
            payload = data[14 + ihl + 8:]
            magic_v1, seq = struct.unpack("!II", payload[:8])
            if magic_v1 == 0x56315631 and seq not in out:
                out[seq] = sec + frac * scale


def hwsim(d: str):
    out = {}
    for f in glob.glob(os.path.join(d, "*m_ping.txt")):
        dist = int(os.path.basename(f).split("m_")[0])
        row = out.setdefault(dist, {k: [] for k in KINDS})
        row["ping_rtt_s"] = [float(m.group(2)) / 1000 for m in map(_RTT.search, open(f)) if m]
        for size in (37, 280):
            p = os.path.join(d, f"{dist}m_udp{size}.json")
            if os.path.exists(p):
                row[f"udp{size}_app_one_way_s"] = [r["one_way_s"] for r in json.load(open(p))]
            tx, rx = (os.path.join(d, f"{dist}m_udp{size}_{w}.pcap") for w in ("tx", "rx"))
            if os.path.exists(tx) and os.path.exists(rx):
                a, b = _pcap(tx), _pcap(rx)
                row[f"udp{size}_one_way_s"] = [b[s] - a[s] for s in sorted(a) if s in b]
    return out


def inet(d: str):
    return {int(os.path.basename(f)[:-6]): json.load(open(f)) for f in glob.glob(os.path.join(d, "*m.json"))}


def main():
    sys.path.insert(0, os.path.expanduser(sys.argv[3] if len(sys.argv) > 3 else "~/twin_inet"))
    from hdsim.eval.twin_validation import v1_network
    a, b = inet(sys.argv[1]), hwsim(sys.argv[2])
    sent = {"ping_rtt_s": 300, "udp37_one_way_s": 300, "udp280_one_way_s": 300}
    res = {}
    for k in KINDS:
        r = v1_network({d: v[k] for d, v in a.items()}, {d: v[k] for d, v in b.items()})
        for dist, row in r["by_distance"].items():
            row["loss_inet"] = 1 - len(a.get(dist, {}).get(k, [])) / sent[k]
            row["loss_hwsim"] = 1 - len(b.get(dist, {}).get(k, [])) / sent[k]
        res[k] = r
    res["pass"] = all(res[k]["pass"] for k in KINDS)
    json.dump(res, sys.stdout, indent=1, default=str)


if __name__ == "__main__":
    main()
