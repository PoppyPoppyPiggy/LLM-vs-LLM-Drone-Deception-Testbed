#!/usr/bin/env bash
# V1, INET side: one run per distance (sequential scheduler, no root, no TAP, no gateway). Results:
# ${V1_OUT:-~/twin_sik_runs/v1_inet}/<distance>m.json = {"ping_rtt_s": [...], "udp37_one_way_s": [...], "udp280_one_way_s": [...]}
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../omnet/env.sh"
OUT="${V1_OUT:-$HOME/twin_sik_runs/v1_inet}"
mkdir -p "$OUT/raw"
cd "$HERE"
opp_run -u Cmdenv -c General -l "$TWIN_OMNET_DIR/src/twin" -l "$TWIN_INET/src/INET" \
    -n ".:$TWIN_OMNET_DIR/src:$TWIN_INET/src" --result-dir="$OUT/raw" omnetpp.ini > "$OUT/run.log"
for f in "$OUT"/raw/*.vec; do
    opp_scavetool export -F JSON -o "${f%.vec}.json" "$f" >/dev/null
done
python3 "$HERE/collect.py" "$OUT"
