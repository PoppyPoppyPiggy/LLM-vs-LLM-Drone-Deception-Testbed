#!/usr/bin/env bash
# Runs the twin in real time under Cmdenv.
#   run.sh Live       containers on their TAPs (after: docker compose up -d; sudo bash generated/net-up.sh);
#                     hdsim's gateway on 127.0.0.1:47800
#   run.sh Offline    no containers, no TAPs, simulated stand-ins; gateway on 127.0.0.1:47811
# Extra arguments go to opp_run (e.g. --sim-time-limit=30s).
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/env.sh"
config="${1:-Offline}"
shift || true
cd "$TWIN_OMNET_DIR"
[[ -f generated/TwinSwarm.ned ]] || { echo "no generated network: python3 -m hdsim.twin.inet_gen <scenario.json>" >&2; exit 1; }
[[ -f src/libtwin.so ]] || { echo "not built: bash build.sh" >&2; exit 1; }
exec opp_run -u Cmdenv -c "$config" -l src/twin -l "$TWIN_INET/src/INET" \
    -n "src:generated:$TWIN_INET/src" --result-dir="${TWIN_RESULTS:-results}" "$@" omnetpp.ini
