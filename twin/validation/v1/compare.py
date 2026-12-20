"""V1 + V1b comparison (spec section 6, rule fixed in d22d19f before any comparison):

  V1 mesh   INET vs mac80211_hwsim + wmediumd. (i) packet error rate within 0.05 at every distance
            (hdsim v1_per); (ii) under background load, one-way delay KS < 0.1 and median within 10 % at every
            distance (hdsim v1_network). Both are judged on the loaded runs, at the levels given by --levels; the
            idle run is reported as descriptive only.
  V1b SiK   the twin's SiK pair vs the firmware reference (v1b_reference.py): latency of 37 B and 280 B frames under
            the measured drone telemetry load, by the KS/median rule; saturated throughput within 10 % (hdsim v1b_sik),
            which checks only the serial-rate model (serial 5760 B/s is below the air capacity, CONSTANTS.md).

  python3 compare.py --inet-idle ~/twin_sik_runs/v1_inet --inet-load ~/twin_sik_runs/v1_inet_load \\
      --hwsim-idle ~/twin_sik_runs/v1_hwsim_idle_<ts> --hwsim-load ~/twin_sik_runs/v1_hwsim_load_<ts> \\
      --v1b ~/twin_sik_runs/v1b [--levels occ15,occ57,occ92] [--hdsim ~/twin_inet] > v1_v1b.json
"""
import argparse
import glob
import json
import os
import re
import struct
import sys

KINDS = ("ping_rtt_s", "udp45_one_way_s", "udp85_one_way_s")   # 109 B and 149 B MAC frames (CONSTANTS.md)
SENT = {k: 1000 for k in KINDS}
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


def hwsim_dir(d: str):
    """<d>/<dist>m/{ping.txt, udp<s>.json, udp<s>_tx.pcap, udp<s>_rx.pcap} -> {dist: {kind: [s]}, ...}."""
    out = {}
    for sub in glob.glob(os.path.join(d, "*m")):
        dist = int(os.path.basename(sub)[:-1])
        row = {k: [] for k in KINDS}
        p = os.path.join(sub, "ping.txt")
        if os.path.exists(p):
            row["ping_rtt_s"] = [float(m.group(2)) / 1000 for m in map(_RTT.search, open(p)) if m]
        for size in (45, 85):
            j = os.path.join(sub, f"udp{size}.json")
            if os.path.exists(j):
                row[f"udp{size}_app_one_way_s"] = [r["one_way_s"] for r in json.load(open(j))]
            tx, rx = (os.path.join(sub, f"udp{size}_{w}.pcap") for w in ("tx", "rx"))
            if os.path.exists(tx) and os.path.exists(rx):
                a, b = _pcap(tx), _pcap(rx)
                row[f"udp{size}_one_way_s"] = [b[s] - a[s] for s in sorted(a) if s in b]
        out[dist] = row
    return out


def inet_dir(d: str):
    return {int(os.path.basename(f)[:-6]): json.load(open(f)) for f in glob.glob(os.path.join(d, "*m.json"))}


def compare_runs(inet, hw, v1_network, v1_per):
    res = {}
    for k in KINDS:
        delay = v1_network({d: v[k] for d, v in inet.items()}, {d: v[k] for d, v in hw.items()})
        per = v1_per({d: (SENT[k] - len(v[k]), SENT[k]) for d, v in inet.items()},
                     {d: (SENT[k] - len(v[k]), SENT[k]) for d, v in hw.items()})
        res[k] = {"delay": delay, "per": per}
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inet-idle"); ap.add_argument("--inet-load", required=True)
    ap.add_argument("--hwsim-idle"); ap.add_argument("--hwsim-load", required=True)
    ap.add_argument("--v1b", required=True)
    ap.add_argument("--levels", default="occ15,occ57,occ92")
    ap.add_argument("--hdsim", default="~/twin_inet")
    a = ap.parse_args()
    sys.path.insert(0, os.path.expanduser(a.hdsim))
    from hdsim.eval.twin_validation import v1_network, v1_per, v1b_sik
    out = {"rule_levels": a.levels.split(",")}
    if a.inet_idle and a.hwsim_idle:
        out["idle_descriptive"] = compare_runs(inet_dir(a.inet_idle), hwsim_dir(a.hwsim_idle), v1_network, v1_per)
    loaded, ok = {}, True
    for lv in out["rule_levels"]:
        r = compare_runs(inet_dir(os.path.join(a.inet_load, lv)), hwsim_dir(os.path.join(a.hwsim_load, lv)),
                         v1_network, v1_per)
        loaded[lv] = r
        ok &= all(r[k]["per"]["pass"] and r[k]["delay"]["pass"] for k in KINDS)
    out["v1_loaded"] = loaded
    out["v1_pass"] = ok
    tw = json.load(open(os.path.join(a.v1b, "twin.json")))
    ref = json.load(open(os.path.join(a.v1b, "reference.json")))
    out["v1b_sik"] = v1b_sik({int(s): v for s, v in tw["latency_s"].items()},
                             {int(s): v for s, v in ref["latency_s"].items()},
                             tw["throughput_Bps"], ref["throughput_Bps"])
    out["v1b_sik"]["reference_capacity_Bps"] = ref.get("capacity_Bps")
    out["v1b_sik"]["serial_limit_Bps"] = ref.get("serial_limit_Bps")
    out["pass"] = out["v1_pass"] and out["v1b_sik"]["pass"]
    json.dump(out, sys.stdout, indent=1, default=str)


if __name__ == "__main__":
    main()
