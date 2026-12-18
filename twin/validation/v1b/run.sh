#!/usr/bin/env bash
# V1b: builds the validation app, runs the twin's SiK pair (Idle37, Idle280, Saturated) and the firmware reference.
# Results: ${V1B_OUT:-~/twin_sik_runs/v1b}/{twin.json, reference.json}. No root, no TAP, no gateway.
set -euo pipefail
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/../../omnet/env.sh"
OUT="${V1B_OUT:-$HOME/twin_sik_runs/v1b}"
[ -e "$OUT/raw" ] && { echo "$OUT/raw exists; move it away first" >&2; exit 1; }
mkdir -p "$OUT/raw"
(cd "$HERE/src" && opp_makemake -f -o v1b -O out --make-so -KINET_PROJ="$TWIN_INET" -DINET_IMPORT \
    '-I$(INET_PROJ)/src' '-L$(INET_PROJ)/src' '-lINET$(D)' >/dev/null && make -s -j4 MODE=release)
cd "$HERE"
for cfg in Idle37 Idle280 Saturated; do
    opp_run -u Cmdenv -c "$cfg" -l "$HERE/src/v1b" -l "$TWIN_OMNET_DIR/src/twin" -l "$TWIN_INET/src/INET" \
        -n "$HERE/src:$TWIN_OMNET_DIR/src:$TWIN_INET/src" --result-dir="$OUT/raw" omnetpp.ini > "$OUT/$cfg.log"
    opp_scavetool export -F JSON -o "$OUT/raw/$cfg.json" "$OUT/raw/$cfg-"*.vec >/dev/null
    opp_scavetool export -F JSON -o "$OUT/raw/$cfg.sca.json" "$OUT/raw/$cfg-"*.sca >/dev/null
done
python3 "$HERE/collect.py" "$OUT"
[ -e "$OUT/reference.json" ] || python3 "$HERE/v1b_reference.py" --out "$OUT/reference.json"
