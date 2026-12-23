"""SITL deployment for the swarm twin (spec section 4 item 1; section 4a items 1, 5, 6).

One container per drone, honeydrone bodies included, all from Damn Vulnerable Drone's flight-controller image
(lite: ArduCopter V4.4.4, built-in physics) pinned by digest, with fixed neutral names (fc1..fcN, gcs). `deployment(n)` is written once:
compose file and network endpoints, which the one-time setup wires (sudo, once per boot). Each container runs a
small supervisor loop: it starts the firmware with the arguments in /twin/args and restarts it whenever /twin/gen
changes. `episode_files(world, slots, out_dir)` writes those files for one episode (frame, sysid, home from the
drone's slot; eeprom wiped), so no episode needs root or a container restart. This module never reads ground
truth: the caller gives every drone's slot (genuine: the world's; honeydrone: its defender story's).

Networking (the pattern already proven on the experiment machine in its earlier OMNeT++ twin): every container
starts with `network_mode: none`; the one-time setup gives it a veth pair whose host end is joined to a TAP by
tc mirred redirect (no Linux bridge: Docker's bridge-nf-call-iptables drops bridged IPv4), and the TAP is read by
the endpoint's INET host (ExtUpperEthernetInterface). Host-side interfaces carry no IP, so the only path out of
a container is through the network twin; its default gateway, .254, is an INET address. The GCS container also
has a management link to the host (where hdsim runs the ground station and the mirror); it reaches the drones
only through the twin (route 10.20.0.0/16 via its INET gateway).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any, Dict, List, Sequence

from hdsim.twin.gcs import CRUISE_ALT_M, HOME_ALT_M, formation_target

# DVD flight-controller-lite (ArduCopter V4.4.4 with SITL's built-in physics, no Gazebo/3D), pinned by digest
# (PC survey 2026-12-17). 민성 12/17: dedicated lite containers for this twin, no 3D simulator.
FC_IMAGE = ("n1ckaleks/damn-vulnerable-drone-flight-controller-lite"
            "@sha256:8af6d11c50f4346cc6c5a3d1cf8eebb225d124cc943629b0674701a024f0fc04")
ARDUCOPTER = "/ardupilot/build/sitl/bin/arducopter"
# DVD companion-computer-lite (runs mavlink-routerd in DVD itself; PC survey 2026-12-17)
COMPANION_IMAGE = ("n1ckaleks/damn-vulnerable-drone-companion-computer-lite"
                   "@sha256:ae13998166e8364da7f109277516aca51e20e6acc8fb155b22640c4b31cd1cb3")
DEFAULTS = "Tools/autotest/default_params/copter.parm,drone.parm"   # DVD's own order (drone.parm last)
GCS_PORT = 14550


def drone_port(service: str) -> int:
    """The ground station's MAVLink port for one flight controller (fcN -> 14560 + N): a mavlink-router UDP
    server endpoint replies only to its most recent peer, so each drone has its own."""
    return 14560 + int(service[2:])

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
            "mac": f"02:00:0a:14:{(i >> 8) & 255:02x}:{i & 255:02x}", "ifname": "lab0", "routes": [],
            **_ifnames(name)}


GCS_IP = "10.20.1.2"
# 192.168.77.0/24: free on the experiment PC (172.17-31/16, 10.13, 10.31, 192.168.0-31, .41 are taken there)
MGMT_SUBNET, HOST_MGMT_IP, GCS_MGMT_PORT = "192.168.77.0/24", "192.168.77.1", 14551
# Empty /twin/args = no episode: the firmware is stopped (stop_files), so it never flies and logs on between runs.
SUPERVISOR = (
    "g=; p=; while :; do n=$(cat /twin/gen 2>/dev/null); "
    "if [ ! -s /twin/args ]; then [ -n \"$p\" ] && kill \"$p\" 2>/dev/null && wait \"$p\"; p=; g=$n; "
    "elif [ \"$n\" != \"$g\" ] || ! kill -0 \"$p\" 2>/dev/null; then "
    "[ -n \"$p\" ] && kill \"$p\" 2>/dev/null && wait \"$p\"; g=$n; "
    f"{ARDUCOPTER} $(cat /twin/args) & p=$!; fi; sleep 0.5; done")


# ArduCopter 4.4.4's defaults for every SRn_* (GCS_Mavlink.cpp); the image's drone.parm raises SR0_* to bench rates.
# Loaded last, so the drone streams only what the ground station requests (gcs.STREAM_RATES_HZ).
SILENT_STREAMS = {f"SR0_{k}": 0 for k in ("RAW_SENS", "EXT_STAT", "RC_CHAN", "RAW_CTRL", "POSITION", "EXTRA1",
                                         "EXTRA2", "EXTRA3", "PARAMS", "ADSB")}


GCS_SYSID = 255          # hdsim's ground station (gcs.PymavlinkLink source_system)


def gcs_router_conf(n_drones: int) -> str:
    """mavlink-router configuration of the ground-station container. Each drone's endpoint stands for that
    drone's own SiK pair, so it passes only what the ground station sends (AllowSrcSysOut); without the filter the
    router floods every drone's telemetry onto every other drone's link. The host endpoint is unfiltered."""
    out = ["[General]", "TcpServerPort = 0", "",
           "[UdpEndpoint host]", "Mode = Normal", f"Address = {HOST_MGMT_IP}", f"Port = {GCS_MGMT_PORT}", ""]
    for i in range(n_drones):
        out += [f"[UdpEndpoint fc{i + 1}]", "Mode = Server", "Address = 0.0.0.0",
                f"Port = {drone_port(f'fc{i + 1}')}", f"AllowSrcSysOut = {GCS_SYSID}", ""]
    return "\n".join(out)


def deployment(n_drones: int) -> Dict[str, Any]:
    """Compose file and network endpoints for GCS + n_drones flight controllers (written once)."""
    gcs = _endpoint("gcs", 1, "10.20.1")
    gcs["routes"] = ["10.20.0.0/16 via 10.20.1.254"]
    services: Dict[str, Any] = {
        "gcs": {
            # MAVLink router: the swarm's UDP 14550 on the twin side <-> hdsim's ground station on the host
            "image": COMPANION_IMAGE,
            "entrypoint": ["mavlink-routerd"],
            "command": ["-c", "/twin-gcs/main.conf"],
            "volumes": ["./gcs:/twin-gcs:ro"],
            "networks": {"mgmt": {}},
        }}
    eps = [gcs]
    for i in range(n_drones):
        name = f"fc{i + 1}"
        services[name] = {
            "image": FC_IMAGE,
            "entrypoint": ["/bin/sh", "-c"],
            "command": [SUPERVISOR.replace("$", "$$")],   # compose would blank $n/$g/$p otherwise
            "working_dir": "/ardupilot",
            # firmware dataflash logs on the host (archived or pruned there), not in the container's layer
            "volumes": [f"./episode/{name}:/twin:ro", f"./logs/{name}:/ardupilot/logs"],
            "network_mode": "none",
        }
        eps.append(_endpoint(name, 10 + i, _net(i)))
    return {"compose": {"name": "hdsim-twin", "services": services,
                        "networks": {"mgmt": {"driver": "bridge",
                                              "ipam": {"config": [{"subnet": MGMT_SUBNET, "gateway": HOST_MGMT_IP}]}}}},
            "endpoints": eps, "gcs_conf": gcs_router_conf(n_drones), "gcs_ip": GCS_IP, "image": FC_IMAGE, "cruise_alt_m": CRUISE_ALT_M}


def episode_files(world: Any, slots: Dict[str, int], out_dir: str, generation: int,
                  sysid_first: Sequence[str] = ()) -> Dict[str, Dict[str, Any]]:
    """Write one episode's firmware arguments; returns opaque name -> {service, sysid, slot, home}.

    A drone's MAVLink system id is its slot + 1, as the swarm numbers its members (the emulator does the same).
    Two bodies on one slot (honeydrones placed without coordination) cannot share an id on one link: the ids in
    `sysid_first` (the operator's own fleet) keep slot + 1, any later claimant on that id gets 100 + k."""
    model, frame_class, frame_type = FRAMES[world.swarm.airframe]
    out: Dict[str, Dict[str, Any]] = {}
    ordered = sorted((n for n in world.nodes if n.id in slots), key=lambda n: n.opaque)
    first = set(sysid_first)
    taken: set = set()
    sysids: Dict[str, int] = {}
    for n in sorted(ordered, key=lambda n: (n.id not in first, n.opaque)):
        want = slots[n.id] + 1
        sid = want if want not in taken and 0 < want < 100 else 100 + len(taken)
        while sid in taken:
            sid += 1
        taken.add(sid)
        sysids[n.id] = sid
    for i, n in enumerate(ordered):
        service, sysid, slot = f"fc{i + 1}", sysids[n.id], slots[n.id]
        tgt = formation_target(world, slot, 0.0)
        home = f"{tgt['lat_int'] / 1e7:.7f},{tgt['lon_int'] / 1e7:.7f},{HOME_ALT_M},{world.swarm.heading0:.1f}"
        args = ["-S", "-w", "--model", model, "--speedup", "1", "--defaults", f"{DEFAULTS},/twin/frame.parm",
                "--sysid", str(sysid), "--home", home, "-I0", f"--serial0=udpclient:{GCS_IP}:{drone_port(service)}"]
        d = os.path.join(out_dir, "episode", service)
        os.makedirs(d, exist_ok=True)
        _write(os.path.join(d, "frame.parm"), param_file({"FRAME_CLASS": frame_class, "FRAME_TYPE": frame_type, "SYSID_THISMAV": sysid, **SILENT_STREAMS}))
        _write(os.path.join(d, "args"), " ".join(args) + "\n")
        _write(os.path.join(d, "gen"), f"{generation}\n")          # last: the supervisor restarts on this
        out[n.opaque] = {"service": service, "sysid": sysid, "slot": slot, "home": home}
    return out


def stop_files(out_dir: str, services: Sequence[str]) -> None:
    """End of an episode: empty args, then a new generation, so each drone's supervisor stops its firmware."""
    for service in services:
        d = os.path.join(out_dir, "episode", service)
        if not os.path.isdir(d):
            continue
        _write(os.path.join(d, "args"), "")
        _write(os.path.join(d, "gen"), f"stop-{time.time_ns()}\n")


def _write(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def param_file(params: Dict[str, Any]) -> str:
    return "".join(f"{k} {v}\n" for k, v in params.items())


def write_deployment(d: Dict[str, Any], out_dir: str) -> None:
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "compose.yaml"), "w") as f:
        json.dump(d["compose"], f, indent=1)
    with open(os.path.join(out_dir, "scenario.json"), "w") as f:
        json.dump({k: v for k, v in d.items() if k not in ("compose", "gcs_conf")}, f, indent=1)
    os.makedirs(os.path.join(out_dir, "gcs"), exist_ok=True)
    with open(os.path.join(out_dir, "gcs", "main.conf"), "w") as f:
        f.write(d["gcs_conf"])


def main(argv=None) -> int:
    """Write the deployment once: python3 -m hdsim.twin.compose --drones 9 --out deploy/twin"""
    import argparse
    p = argparse.ArgumentParser(description="Write the swarm twin's compose file and scenario.json.")
    p.add_argument("--drones", type=int, default=9, help="drones per swarm (n_nodes - 1)")
    p.add_argument("--out", default="deploy/twin")
    a = p.parse_args(argv)
    d = deployment(a.drones)
    write_deployment(d, a.out)
    for e in d["endpoints"]:
        if e["service"] != "gcs":
            os.makedirs(os.path.join(a.out, "episode", e["service"]), exist_ok=True)
            # made here as the user: a bind-mount source docker has to create is root's, and the firmware (uid 1000)
            # then cannot open its dataflash log and exits (smoke_twin10)
            os.makedirs(os.path.join(a.out, "logs", e["service"]), exist_ok=True)
    print(f"wrote {a.out}/compose.yaml and scenario.json ({a.drones} drones + gcs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
