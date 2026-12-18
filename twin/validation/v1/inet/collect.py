"""Splits each INET V1 run into ping RTTs and per-size one-way UDP delays (by the send windows in omnetpp.ini),
plus the sent counts for the packet error rate. Loaded runs go to <out>/<level>/<d>m.json."""
import glob
import json
import os
import sys

WINDOWS = {"udp37_one_way_s": (40.0, 85.0), "udp280_one_way_s": (85.0, 130.0)}


def main(out: str) -> None:
    sent = {}
    for f in sorted(glob.glob(os.path.join(out, "raw", "*.sca.json"))):
        for run in json.load(open(f)).values():
            key = (run["itervars"].get("load"), int(float(run["itervars"]["d"])))
            s = {}
            for sc in run.get("scalars") or []:
                m, n, v = sc["module"], sc["name"], sc["value"]
                if m.endswith(".a.app[0]") and n == "pingTxSeq:count":
                    s["ping_rtt_s"] = int(v) - 3                      # 3 warm-up pings dropped
                elif m.endswith(".a.app[1]") and n == "packetSent:count":
                    s["udp37_one_way_s"] = int(v)
                elif m.endswith(".a.app[2]") and n == "packetSent:count":
                    s["udp280_one_way_s"] = int(v)
                elif m.endswith(".c.app[0]") and n == "packetSent:count":
                    s["background_sent"] = int(v)
                elif m.endswith(".b.app[1]") and n == "packetReceived:count":
                    s["background_received"] = int(v)
            sent[key] = s
    for f in sorted(glob.glob(os.path.join(out, "raw", "*.json"))):
        if f.endswith(".sca.json"):
            continue
        for run in json.load(open(f)).values():
            load = run["itervars"].get("load")
            dist = int(float(run["itervars"]["d"]))
            res = {"ping_rtt_s": [], **{k: [] for k in WINDOWS}}
            for v in run.get("vectors") or []:
                if v["name"].startswith("rtt"):
                    res["ping_rtt_s"] = list(v["value"])[3:]     # 3 warm-up pings (ARP)
                elif v["name"].startswith("oneWay"):
                    for t, x in zip(v["time"], v["value"]):
                        for k, (lo, hi) in WINDOWS.items():
                            if lo <= t < hi:
                                res[k].append(x)
            res["sent"] = sent.get((load, dist), {})
            d = os.path.join(out, load.strip('"')) if load else out
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, f"{dist}m.json"), "w") as g:
                json.dump(res, g)
            print(load or "idle", dist, {k: len(x) for k, x in res.items() if k != "sent"}, res["sent"])


if __name__ == "__main__":
    main(sys.argv[1])
