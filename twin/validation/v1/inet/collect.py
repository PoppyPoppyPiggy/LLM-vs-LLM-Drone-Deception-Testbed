"""Splits each INET V1 run into ping RTTs and per-size one-way UDP delays (by the send windows in omnetpp.ini)."""
import glob
import json
import os
import sys

WINDOWS = {"udp37_one_way_s": (40.0, 85.0), "udp280_one_way_s": (85.0, 130.0)}


def main(out: str) -> None:
    for f in sorted(glob.glob(os.path.join(out, "raw", "*.json"))):
        runs = json.load(open(f))
        for run in runs.values():
            dist = int(float(run["itervars"]["d"]))
            res = {"ping_rtt_s": [], **{k: [] for k in WINDOWS}}
            for v in run.get("vectors") or []:
                if v["name"].startswith("rtt"):
                    res["ping_rtt_s"] = list(v["value"])[3:]     # 3 warm-up pings (ARP), as v1_hwsim.sh
                elif v["name"].startswith("oneWay"):
                    for t, x in zip(v["time"], v["value"]):
                        for k, (lo, hi) in WINDOWS.items():
                            if lo <= t < hi:
                                res[k].append(x)
            with open(os.path.join(out, f"{dist}m.json"), "w") as g:
                json.dump(res, g)
            print(dist, {k: len(x) for k, x in res.items()})


if __name__ == "__main__":
    main(sys.argv[1])
