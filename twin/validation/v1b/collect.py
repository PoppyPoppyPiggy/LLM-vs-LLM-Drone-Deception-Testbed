"""Twin side of V1b: one-way latency per probe frame size under the measured telemetry load (Load runs) and
delivered bytes/s over 1.5-8.5 s (saturated: 0.5 s warm-up, 7.0 s measured)."""
import json
import os
import sys


def vectors(path):
    for run in json.load(open(path)).values():
        for v in run.get("vectors") or []:
            yield v


def main(out):
    raw = os.path.join(out, "raw")
    res = {"latency_s": {}, "sent": {}}
    for size in (37, 280):
        lat = []
        for v in vectors(os.path.join(raw, f"Load{size}.json")):
            if v["name"].startswith("endToEndDelay") and v["module"].endswith(".b.app[0]"):
                lat = list(v["value"])
        res["latency_s"][str(size)] = lat
        for run in json.load(open(os.path.join(raw, f"Load{size}.sca.json"))).values():
            for s in run.get("scalars") or []:
                if s["name"] == "framesSent" and s["module"].endswith(".a.app[0]"):
                    res["sent"][str(size)] = int(s["value"])
    got = 0
    for v in vectors(os.path.join(raw, "Saturated.json")):
        if v["name"].startswith("packetReceived"):
            got = sum(b for t, b in zip(v["time"], v["value"]) if 1.5 <= t < 8.5)
    res["throughput_Bps"] = got / 7.0
    json.dump(res, open(os.path.join(out, "twin.json"), "w"))
    print({k: len(v) for k, v in res["latency_s"].items()}, "sent", res["sent"], "saturated run measured")


if __name__ == "__main__":
    main(sys.argv[1])
