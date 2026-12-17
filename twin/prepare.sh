#!/usr/bin/env bash
# One-time preparation of the swarm twin on the experiment machine. Needs no root.
# Afterwards, once per boot:   sudo bash twin/omnet/generated/net-up.sh     (the only step that needs sudo)
# Then for a round:            bash twin/omnet/run.sh Live   (keep it running)   and   .venv-twin/bin/python -m hdsim.run experiments/hd_twin.yaml
# Touches only the hdsim-twin compose project (dedicated DVD lite containers); never another project's containers.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."
DRONES="${DRONES:-9}"                      # n_nodes - 1 of the round (hd_twin.yaml: n_nodes 10)

echo "== 1/5 pymavlink for the ground station (private venv .venv-twin; the system python is not changed)"
# PEP 668 systems refuse pip --user; the venv sees the system packages hdsim already uses and adds only pymavlink.
# Every twin command (compose, inet_gen, preflight, hdsim.run with hd_twin.yaml) runs with .venv-twin/bin/python.
if [ ! -x .venv-twin/bin/python ]; then
  python3 -m venv --system-site-packages .venv-twin || {
    echo "python3 -m venv failed (Ubuntu needs the python3-venv package: sudo apt install python3-venv)"; exit 1; }
fi
PY=.venv-twin/bin/python
"$PY" -c "import pymavlink" 2>/dev/null || "$PY" -m pip install "pymavlink==2.4.50"
"$PY" -c "import pymavlink; print('pymavlink', pymavlink.__version__ if hasattr(pymavlink, '__version__') else 'ok')"

echo "== 2/5 deployment: compose.yaml + scenario.json in deploy/twin"
"$PY" -m hdsim.twin.compose --drones "$DRONES" --out deploy/twin

echo "== 3/5 INET network files from scenario.json (NED, ini, net-up.sh, net-down.sh)"
"$PY" -m hdsim.twin.inet_gen deploy/twin/scenario.json

echo "== 4/5 build the twin's OMNeT++ library"
bash twin/omnet/build.sh

echo "== 5/5 start the dedicated containers (images pinned by digest)"
(cd deploy/twin && docker compose -p hdsim-twin up -d)
docker ps --filter label=com.docker.compose.project=hdsim-twin --format '{{.Names}}  {{.Status}}'

cat <<'NEXT'

Next (once per boot, needs sudo; wires each container to its TAP through the network twin, nothing else):
    sudo bash twin/omnet/generated/net-up.sh
Undo:
    sudo bash twin/omnet/generated/net-down.sh ; (cd deploy/twin && docker compose -p hdsim-twin down)
NEXT
