#!/bin/bash
# V1 under background load (spec section 6, rule ii): three radios, Poisson background from radio c to b.
# Same safety and restore steps as v1_hwsim.sh. Run once, as:  sudo bash v1_hwsim_load.sh
exec bash "$(cd "$(dirname "$0")" && pwd)/v1_hwsim.sh" load
