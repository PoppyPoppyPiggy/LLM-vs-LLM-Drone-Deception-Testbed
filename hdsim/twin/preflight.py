"""Preflight gate run before every twin episode (spec section 8).

`check` is pure: it takes what was observed and returns (ok, reasons). Any reason stops the round; nothing is
silently continued. `python3 -m hdsim.twin.preflight` gathers the observations on the experiment machine
(listens to the swarm's MAVLink, asks the twin gateway for health, checks disk and Ollama) and prints the result.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import time
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, List, Sequence, Tuple

from hdsim.twin.mirror import Mirror


@dataclass(frozen=True)
class Limits:
    heartbeat_max_age_s: float = 3.0      # ArduPilot sends HEARTBEAT at 1 Hz
    mirror_max_age_s: float = 1.0         # spec section 5: mirror freshness < 1 s per drone
    rt_lag_p99_ms: float = 5.0            # spec section 5: INET real-time lag p99 < 5 ms
    disk_free_gb: float = 20.0            # spec section 8


def check(mirror: Mirror, sysids: Sequence[int], t: float, health: Dict[str, Any], disk_free_gb: float,
          ollama_ok: bool, formation_ok: bool, limits: Limits = Limits()) -> Tuple[bool, List[str]]:
    reasons: List[str] = []
    for s in sysids:
        if s not in mirror.series or "HEARTBEAT" not in mirror.series[s]:
            reasons.append(f"sysid {s}: no heartbeat received")
            continue
        st = mirror.state(s, t)
        hb_t = mirror.series[s]["HEARTBEAT"][0][-1]
        if t - hb_t > limits.heartbeat_max_age_s:
            reasons.append(f"sysid {s}: last heartbeat {t - hb_t:.1f} s ago")
        if not st["params_complete"]:
            reasons.append(f"sysid {s}: parameter table incomplete "
                           f"({len(st['params'])} of {st['param_count'] or '?'})")
        if "autopilot_version" not in st:
            reasons.append(f"sysid {s}: no AUTOPILOT_VERSION")
    fresh, stale = mirror.fresh([s for s in sysids if s in mirror.series], t, limits.mirror_max_age_s)
    if not fresh:
        reasons.append(f"mirror stale for sysid {', '.join(map(str, stale))} (> {limits.mirror_max_age_s} s)")
    if not health.get("ok"):
        reasons.append(f"twin unhealthy: {health.get('reason', 'no reason given')}")
    lag = health.get("rt_lag_p99_ms")
    if lag is not None and lag > limits.rt_lag_p99_ms:
        reasons.append(f"INET real-time lag p99 {lag} ms > {limits.rt_lag_p99_ms} ms")
    if disk_free_gb < limits.disk_free_gb:
        reasons.append(f"disk free {disk_free_gb:.0f} GB < {limits.disk_free_gb:.0f} GB")
    if not ollama_ok:
        reasons.append("Ollama not ready")
    if not formation_ok:
        reasons.append("formation not reached")
    return not reasons, reasons


# ── live gathering (experiment machine only; never run in CI) ──

def _ollama_ok(url: str) -> bool:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/tags", timeout=5) as r:
            return r.status == 200
    except OSError:
        return False


async def _gather(args: argparse.Namespace) -> Dict[str, Any]:
    from hdsim.twin.gateway import InetGateway
    from hdsim.twin.gcs import CRUISE_ALT_M, PymavlinkLink

    mirror, link, t0 = Mirror(), PymavlinkLink(args.mavlink), time.monotonic()
    while time.monotonic() - t0 < args.listen_s:
        msg = await link.recv(0.2)
        if msg is not None:
            sysid, mtype, fields = msg
            mirror.ingest(sysid, mtype, fields, time.monotonic() - t0)
    t = time.monotonic() - t0
    try:
        gw = await InetGateway.connect(args.twin)
        health = await gw.health()
        await gw.close()
    except (OSError, RuntimeError) as e:
        health = {"ok": False, "reason": f"gateway {args.twin}: {e}"}
    alts = [p.get("relative_alt", 0) / 1000.0 for p in mirror.positions(t).values()]
    formation_ok = len(alts) >= len(args.sysids) and all(a >= 0.8 * CRUISE_ALT_M for a in alts)
    ok, reasons = check(mirror, args.sysids, t, health, shutil.disk_usage(args.disk).free / 1e9,
                        _ollama_ok(args.ollama), formation_ok)
    return {"ok": ok, "reasons": reasons, "mirror": mirror.summary(), "health": health}


def main(argv: Sequence[str] = ()) -> int:
    p = argparse.ArgumentParser(description="Check that the swarm twin is ready for an episode.")
    p.add_argument("--sysids", type=int, nargs="+", required=True)
    p.add_argument("--mavlink", default="udpin:0.0.0.0:14550", help="where the GCS hears the swarm")
    p.add_argument("--twin", default="127.0.0.1:47800", help="twin gateway address")
    p.add_argument("--ollama", default="http://127.0.0.1:11435")
    p.add_argument("--disk", default=".")
    p.add_argument("--listen-s", type=float, default=15.0)
    args = p.parse_args(list(argv) or None)
    out = asyncio.run(_gather(args))
    print(json.dumps(out, indent=1, default=str))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
