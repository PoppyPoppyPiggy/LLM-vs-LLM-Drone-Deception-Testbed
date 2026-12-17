"""Bring-up check of the live swarm, with no episode and no LLM: per-episode firmware files, the ground station's
mission upload, arming, takeoff and AUTO, then N seconds of telemetry through the network twin. Benign ground
station traffic only; nothing is sent by an attacker.

    .venv-twin/bin/python -m hdsim.twin.bringup --seed 0 --hold 60
"""
import argparse
import asyncio
import json
import time
from typing import Any, Dict


async def run(seed: int, n_nodes: int, honey_ratio: float, twin_dir: str, addr: str, mavlink: str,
              bring_up_s: float, hold_s: float) -> Dict[str, Any]:
    from hdsim.skills.catalog import load_attack_skills
    from hdsim.twin.gateway import InetGateway
    from hdsim.twin.gcs import PymavlinkLink
    from hdsim.twin.live import LiveTwin
    from hdsim.world import build_world
    w = build_world(n_nodes, honey_ratio, seed, load_attack_skills(), honey_roles=("follower", "relay"))
    drones = [n for n in w.nodes if n.role != "gcs"]
    gcs = next(n for n in w.nodes if n.role == "gcs")
    t0 = time.monotonic()
    tw = LiveTwin(w, await InetGateway.connect(addr), PymavlinkLink(mavlink), twin_dir,
                  {n.id: n.slot for n in drones}, [n.id for n in drones if n.theta != "honey"], gcs.opaque,
                  lambda: time.monotonic() - t0, horizon_s=bring_up_s + hold_s + 60)
    out: Dict[str, Any] = {}
    try:
        ok = await tw.open(bring_up_s)
        out["bring_up_ok"], out["bring_up_s"], out["problem"] = ok, round(time.monotonic() - t0, 1), tw.problem
        if ok:
            await asyncio.sleep(hold_s)
        out["health"] = await tw.health()
        out["services"] = {f["service"]: {"sysid": f["sysid"], "slot": f["slot"]} for f in tw.files.values()}
        out["mirror"] = tw.mirror.summary()
    finally:
        await tw.close()
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--n-nodes", type=int, default=10)
    ap.add_argument("--honey-ratio", type=float, default=0.35)
    ap.add_argument("--twin-dir", default="deploy/twin")
    ap.add_argument("--addr", default="127.0.0.1:47800")
    ap.add_argument("--mavlink", default="udpin:0.0.0.0:14551")
    ap.add_argument("--bring-up", type=float, default=180.0)
    ap.add_argument("--hold", type=float, default=60.0)
    a = ap.parse_args(argv)
    r = asyncio.run(run(a.seed, a.n_nodes, a.honey_ratio, a.twin_dir, a.addr, a.mavlink, a.bring_up, a.hold))
    print(json.dumps(r, indent=1, default=str))
    return 0 if r.get("bring_up_ok") and r.get("health", {}).get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
