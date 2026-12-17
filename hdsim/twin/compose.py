"""SITL compose plan for the swarm twin (spec section 4, item 1; section 4a items 1, 5, 6).

One container per drone, honeydrone bodies included, all from Damn Vulnerable Drone's flight-controller image
(ArduCopter V4.4.4) pinned by digest. Service names are the agents' opaque names (d0, d1, ...), so nothing in
the compose file tells a genuine drone from a honeydrone. This module never reads ground truth: the caller gives
every drone's slot (genuine: the world's; honeydrone: its defender story's).

Networking: each container sits alone on its own Linux bridge (br_<name>) whose IPv4 the host does not own
(`inhibit_ipv4`); the default gateway, .254, is the INET host bound to tap_<name> on that bridge. So every packet
the drone sends leaves through the network twin; the host never routes between bridges.

The episode calls write(plan(world, slots), out_dir) once the defender has placed its honeydrones; that writes
compose.yaml (JSON, which is YAML), params/<name>.parm and scenario.json (read by the INET network and the
one-time setup script). The GCS container's entry point (hdsim.twin.gcs_main) and image come in unit 5.
Needs Docker >= 26 for inhibit_ipv4 on bridge networks.
"""
from __future__ import annotations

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


def plan(world: Any, slots: Dict[str, int], gcs_service: str = "gcs") -> Dict[str, Any]:
    """slots: node id -> formation slot for every drone (GCS excluded)."""
    model, frame_class, frame_type = FRAMES[world.swarm.airframe]
    gcs_ip = "10.20.1.2"
    services: Dict[str, Any] = {}
    networks: Dict[str, Any] = {}
    drones: List[Dict[str, Any]] = []

    def bridge_net(name: str, prefix: str) -> str:
        net = f"n_{name}"
        networks[net] = {
            "driver": "bridge",
            "driver_opts": {"com.docker.network.bridge.name": f"br_{name}",
                            "com.docker.network.bridge.inhibit_ipv4": "true"},
            "ipam": {"config": [{"subnet": f"{prefix}.0/24", "gateway": f"{prefix}.254"}]},
        }
        return net

    gnet = bridge_net(gcs_service, "10.20.1")
    services[gcs_service] = {
        "build": {"context": ".", "dockerfile": "gcs.Dockerfile"},
        "command": ["python3", "-m", "hdsim.twin.gcs_main", "--listen", f"udpin:0.0.0.0:{GCS_PORT}"],
        "networks": {gnet: {"ipv4_address": gcs_ip}},
    }
    ordered = sorted((n for n in world.nodes if n.id in slots), key=lambda n: n.opaque)
    for i, n in enumerate(ordered):
        name, sysid, slot = n.opaque, i + 1, slots[n.id]
        tgt = formation_target(world, slot, 0.0)
        home = f"{tgt['lat_int'] / 1e7:.7f},{tgt['lon_int'] / 1e7:.7f},{HOME_ALT_M},{world.swarm.heading0:.1f}"
        prefix = _net(i)
        net = bridge_net(name, prefix)
        services[name] = {
            "image": FC_IMAGE,
            "entrypoint": [ARDUCOPTER],
            "working_dir": "/ardupilot",
            "command": ["-S", "--model", model, "--speedup", "1", "--defaults", f"{DEFAULTS},/twin/{name}.parm",
                        "--sysid", str(sysid), "--home", home, "-I0",
                        f"--serial0=udpclient:{gcs_ip}:{GCS_PORT}"],
            "volumes": [f"./params/{name}.parm:/twin/{name}.parm:ro"],
            "networks": {net: {"ipv4_address": f"{prefix}.2"}},
        }
        drones.append({"node": n.id, "service": name, "sysid": sysid, "slot": slot, "home": home,
                       "ip": f"{prefix}.2", "inet_ip": f"{prefix}.254", "bridge": f"br_{name}",
                       "tap": f"tap_{name}", "network": net,
                       "params": {"FRAME_CLASS": frame_class, "FRAME_TYPE": frame_type}})
    return {
        "compose": {"name": "hdsim-twin", "services": services, "networks": networks},
        "drones": drones,
        "gcs_ip": gcs_ip,
        "gcs": {"service": gcs_service, "ip": gcs_ip, "inet_ip": "10.20.1.254", "bridge": f"br_{gcs_service}",
                "tap": f"tap_{gcs_service}", "network": gnet},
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
