#!/usr/bin/env bash
# V1, INET side (sequential scheduler, no root, no TAP, no gateway).
#   run.sh            idle pair, one run per distance  -> ${V1_OUT:-~/twin_sik_runs/v1_inet}/<d>m.json
#   run.sh Load       loaded, per level and distance   -> ${V1_OUT:-~/twin_sik_runs/v1_inet_load}/<level>/<d>m.json
#   occupancy check:  opp_run -c Occupancy ... then python3 occupancy.py <raw dir>  (see omnetpp.ini)
# <d>m.json = {"ping_rtt_s": [...], "udp45_one_way_s": [...], "udp85_one_way_s": [...], "sent": {...}}
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../../omnet/env.sh"
CFG="${1:-General}"
if [ "$CFG" = General ]; then OUT="${V1_OUT:-$HOME/twin_sik_runs/v1_inet}"; else OUT="${V1_OUT:-$HOME/twin_sik_runs/v1_inet_load}"; fi
[ -e "$OUT/raw" ] && { echo "$OUT/raw exists; move it away first" >&2; exit 1; }
mkdir -p "$OUT/raw"
cd "$HERE"
opp_run -u Cmdenv -c "$CFG" -l "$TWIN_OMNET_DIR/src/twin" -l "$TWIN_INET/src/INET" \
    -n ".:$TWIN_OMNET_DIR/src:$TWIN_INET/src" --result-dir="$OUT/raw" omnetpp.ini > "$OUT/run.log"
for f in "$OUT"/raw/*.vec; do
    opp_scavetool export -F JSON -o "${f%.vec}.json" "$f" >/dev/null
done
for f in "$OUT"/raw/*.sca; do
    opp_scavetool export -F JSON -o "${f%.sca}.sca.json" "$f" >/dev/null
done
python3 "$HERE/collect.py" "$OUT"
