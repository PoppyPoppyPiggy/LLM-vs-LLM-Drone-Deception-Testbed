#!/bin/bash
# V1 under background load (spec section 6, rule ii): ten radios; 8 send Poisson background to b at 15/57/92 % occupancy.
# Same safety and restore steps as v1_hwsim.sh. Run once, as:  sudo bash v1_hwsim_load.sh
exec bash "$(cd "$(dirname "$0")" && pwd)/v1_hwsim.sh" load
