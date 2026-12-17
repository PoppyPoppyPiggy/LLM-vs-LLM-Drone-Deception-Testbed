#!/usr/bin/env bash
# source only: OMNeT++ 6.0.3 and the emulation build of INET 4.5.4 (the same as Digital_tiwn_by_omnet's live twin).
TWIN_OMNET_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TWIN_OMNET_ROOT="${TWIN_OMNET_ROOT:-$HOME/omnetpp-6.0.3}"
TWIN_INET="${TWIN_INET:-$HOME/inet-4.5.4-emu}"
for d in "$TWIN_OMNET_ROOT" "$TWIN_INET"; do
    [[ -f "$d/setenv" ]] || { echo "not installed: $d" >&2; return 1; }
done
[[ -f "$TWIN_INET/src/libINET.so" ]] || { echo "no INET emulation build in $TWIN_INET/src" >&2; return 1; }
set +u
source "$TWIN_OMNET_ROOT/setenv" -q
source "$TWIN_INET/setenv" -q
set -u
export LD_LIBRARY_PATH="$TWIN_OMNET_ROOT/lib:$TWIN_INET/src:$TWIN_OMNET_DIR/src:${LD_LIBRARY_PATH:-}"
export TWIN_OMNET_DIR TWIN_OMNET_ROOT TWIN_INET
