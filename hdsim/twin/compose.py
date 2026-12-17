"""SITL compose plan for the swarm twin (spec section 4, item 1; section 4a items 1, 5, 6).

One container per drone, honeydrone bodies included, all from Damn Vulnerable Drone's flight-controller image
(ArduCopter V4.4.4) pinned by digest. Service names are the agents' opaque names (d0, d1, ...), so nothing in
the compose file tells a genuine drone from a honeydrone. This module never reads ground truth: the caller gives
every drone's slot (genuine: the world's; honeydrone: its defender story's).

Networking (the pattern already proven on the experiment machine in its earlier OMNeT++ twin): every container
starts with `network_mode: none`; the one-time setup gives it a veth pair whose host end is joined to a TAP by
tc mirred redirect (no Linux bridge: Docker's bridge-nf-call-iptables drops bridged IPv4), and the TAP is read by
the drone's INET host (ExtUpperEthernetInterface). Host-side interfaces carry no IP, so the only path out of a
container is through the network twin; its default gateway, .254, is an INET address.

The episode calls write(plan(world, slots), out_dir) once the defender has placed its honeydrones; that writes
compose.yaml (JSON, which is YAML), params/<name>.parm and scenario.json (read by the INET network and the
one-time setup script). The GCS container's entry point (hdsim.twin.gcs_main) and image come in unit 5.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List

from hdsim.twin.gcs import CRUISE_ALT_M, HOME_ALT_M, formation_target

# n1ckaleks/damn-vulnerable-drone-flight-controller, the digest Damn Vulnerable Drone pins (PC survey 2026-12-17)
FC_IMAGE = ("n1ckaleks/damn-vulnerable-drone-flight-controller"
            "@sha256:3dccb72aed4b7922a3d613bc6e3953f71135ea2da3fec6b5c9cbb1675f88e891")
ARDUCOPTER = "/ardupilot/build/sitl/bin/arducopter"
DEFAULTS = "Tools/autotest/default_params/copter.parm,drone.parm"   # DVD's own order (drone.parm last)
GCS_PORT = 14550

# hdsim airframe -> (SITL --model, FRAME_CLASS, FRAME_TYPE). DVD's drone.parm is a quad X (class 1, type 1).
FRAMES = {
    "quad-x": ("x", 1, 1),
    "hexa": ("hexax", 2, 1),
    "octo": ("octa", 3, 0),       # SITL's octa frame is the plus layout
}


def _net(i: int) -> str:
    return f"10.20.{10 + i}"


def _ifnames(name: str) -> Dict[str, str]:
    h = hashlib.sha1(f"hdsim-twin:{name}".encode()).hexdigest()[:8]     # Linux names are at most 15 chars
    return {"tap": f"hdt{h}", "veth_host": f"hdh{h}", "veth_ctr": f"hdc{h}"}


def _endpoint(name: str, i: int, prefix: str) -> Dict[str, Any]:
    return {"service": name, "ip": f"{prefix}.2", "prefix_len": 24, "gateway": f"{prefix}.254",
            "mac": f"02:00:0a:14:{(i >> 8) & 255:02x}:{i & 255:02x}", "ifname": "lab0", **_ifnames(name)}


def plan(world: Any, slots: Dict[str, int], gcs_service: str = "gcs") -> Dict[str, Any]:
    """slots: node id -> formation slot for every drone (GCS excluded)."""
    model, frame_class, frame_type = FRAMES[world.swarm.airframe]
    gcs = _endpoint(gcs_service, 1, "10.20.1")
    services: Dict[str, Any] = {
        gcs_service: {
            "build": {"context": ".", "dockerfile": "gcs.Dockerfile"},
            "command": ["python3", "-m", "hdsim.twin.gcs_main", "--listen", f"udpin:0.0.0.0:{GCS_PORT}"],
            "network_mode": "none",
        }}
    drones: List[Dict[str, Any]] = []
    ordered = sorted((n for n in world.nodes if n.id in slots), key=lambda n: n.opaque)
    for i, n in enumerate(ordered):
        name, sysid, slot = n.opaque, i + 1, slots[n.id]
        tgt = formation_target(world, slot, 0.0)
        home = f"{tgt['lat_int'] / 1e7:.7f},{tgt['lon_int'] / 1e7:.7f},{HOME_ALT_M},{world.swarm.heading0:.1f}"
        services[name] = {
            "image": FC_IMAGE,
            "entrypoint": [ARDUCOPTER],
            "working_dir": "/ardupilot",
            "command": ["-S", "--model", model, "--speedup", "1", "--defaults", f"{DEFAULTS},/twin/{name}.parm",
                        "--sysid", str(sysid), "--home", home, "-I0",
                        f"--serial0=udpclient:{gcs['ip']}:{GCS_PORT}"],
            "volumes": [f"./params/{name}.parm:/twin/{name}.parm:ro"],
            "network_mode": "none",
        }
        drones.append({"node": n.id, "sysid": sysid, "slot": slot, "home": home, "model": model,
                       "params": {"FRAME_CLASS": frame_class, "FRAME_TYPE": frame_type},
                       **_endpoint(name, 10 + i, _net(i))})
    return {
        "compose": {"name": "hdsim-twin", "services": services},
        "drones": drones,
        "gcs": gcs,
        "gcs_ip": gcs["ip"],
        "cruise_alt_m": CRUISE_ALT_M,
        "image": FC_IMAGE,
    }


def param_file(params: Dict[str, Any]) -> str:
    return "".join(f"{k} {v}\n" for k, v in params.items())


def write(p: Dict[str, Any], out_dir: str) -> None:
    import os
    os.makedirs(os.path.join(out_dir, "params"), exist_ok=True)
    with open(os.path.join(out_dir, "compose.yaml"), "w") as f:
        json.dump(p["compose"], f, indent=1)
    for d in p["drones"]:
        with open(os.path.join(out_dir, "params", f"{d['service']}.parm"), "w") as f:
            f.write(param_file(d["params"]))
    scenario = {k: v for k, v in p.items() if k != "compose"}
    for d in scenario["drones"]:
        d.pop("node", None)            # internal ids stay out of files the network side reads
    with open(os.path.join(out_dir, "scenario.json"), "w") as f:
        json.dump(scenario, f, indent=1)
