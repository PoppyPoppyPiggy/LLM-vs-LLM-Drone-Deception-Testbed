"""Channel occupancy of the INET load levels (omnetpp.ini [Config Occupancy]), by Jardosh et al., "Understanding
congestion in IEEE 802.11b wireless networks", IMC 2005, section 5.1: busy time per frame, Eq. 2 (data: DIFS + DATA)
and Eq. 5 (ACK: SIFS + ACK), backoff not counted (D_BO = 0), summed over a 1 s period and expressed as a percentage
(Eq. 8). Their 802.11b timings are replaced by 802.11a OFDM at 6 Mbit/s (CONSTANTS.md): slot 9, SIFS 16,
DIFS = SIFS + 2 slots = 34 us, frame = 20 us preamble + SIGNAL, then 4 us symbols of 24 data bits carrying
16 service bits + 8 * bytes + 6 tail bits. Bytes are the MAC frame with FCS, as INET's Dcf emits it.

Two sums are reported:
  sniffer_pct  the frames b's radio decodes or sends, as Jardosh et al.'s sniffers measured (frames lost to
               collisions are not decoded, so they are not counted); this is the measure the levels are judged on;
  all_tx_pct   every transmission of every radio, collided ones included (an upper bound; can exceed 100 %
               because overlapping transmissions are each counted).

  python3 occupancy.py <dir with exported vector JSON> [window_start_s window_end_s]
Prints one JSON line per level: mean, min and max over the 1 s periods, its target, and the pass flag
|mean sniffer_pct - target| <= 2 points.
"""
import glob
import json
import math
import os
import sys

SIFS, DIFS, ACK_BYTES = 16e-6, 34e-6, 14
TARGET = {"occ15": 15.0, "occ57": 57.0, "occ92": 92.0}
SENT, RECV = "packetSentToPeer:vector(packetBytes)", "packetReceivedFromPeer:vector(packetBytes)"


def airtime(nbytes: int) -> float:
    return 20e-6 + 4e-6 * math.ceil((16 + 8 * nbytes + 6) / 24)


def busy(nbytes: int) -> float:
    return (SIFS if nbytes == ACK_BYTES else DIFS) + airtime(nbytes)


def _stats(per):
    u = [100 * x for x in per]
    return round(sum(u) / len(u), 2), round(min(u), 2), round(max(u), 2)


def main(d: str, lo: float = 5.0, hi: float = 25.0) -> None:
    for f in sorted(glob.glob(os.path.join(d, "*.json"))):
        if f.endswith(".sca.json"):
            continue
        for run in json.load(open(f)).values():
            load = run["itervars"]["load"].strip('"')
            n = int(hi - lo)
            sniff, alltx = [0.0] * n, [0.0] * n
            counts = {"sniffer_frames": 0, "all_tx_frames": 0}
            for v in run.get("vectors") or []:
                at_b = ".b.wlan[0]." in v["module"]
                if v["name"] not in (SENT, RECV):
                    continue
                for t, b in zip(v["time"], v["value"]):
                    if not lo <= t < hi:
                        continue
                    i, x = int(t - lo), busy(int(b))
                    if v["name"] == SENT:
                        alltx[i] += x
                        counts["all_tx_frames"] += 1
                    if at_b:
                        sniff[i] += x
                        counts["sniffer_frames"] += 1
            s, a = _stats(sniff), _stats(alltx)
            tgt = TARGET.get(load)
            print(json.dumps({"level": load, "target_pct": tgt, "sniffer_pct": {"mean": s[0], "min": s[1], "max": s[2]},
                              "all_tx_pct": {"mean": a[0], "min": a[1], "max": a[2]}, **counts, "seconds": n,
                              "window_s": [lo, hi], "pass": tgt is not None and abs(s[0] - tgt) <= 2.0}))


if __name__ == "__main__":
    main(sys.argv[1], *map(float, sys.argv[2:4]))
