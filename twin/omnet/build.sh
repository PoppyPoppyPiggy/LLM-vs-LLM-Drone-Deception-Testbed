#!/usr/bin/env bash
# Builds libtwin.so (twin/omnet/src) against the INET 4.5.4 emulation build. No root, no network, no containers.
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/env.sh"
cd "$TWIN_OMNET_DIR/src"
opp_makemake -f -o twin -O out --make-so -KINET_PROJ="$TWIN_INET" -DINET_IMPORT \
    '-I$(INET_PROJ)/src' '-L$(INET_PROJ)/src' '-lINET$(D)'
make -j"${JOBS:-8}" MODE=release      # modest by default: the PC may be running an experiment
echo "built $TWIN_OMNET_DIR/src/libtwin.so"
