#!/bin/bash
# V1 network validation, Linux side (spec section 6): the real Linux 802.11 stack (mac80211 + mac80211_hwsim) with
# wmediumd as the medium, at the distances and traffic fixed below. The INET side runs the same radios, positions
# and traffic (twin/validation/v1/inet, no root). compare.py feeds both to hdsim.eval.twin_validation.
# Every constant below has its source in CONSTANTS.md (a citation or a measurement from the twin's episodes).
#
#   sudo bash v1_hwsim.sh idle     probe pair a -> b only, descriptive
#   sudo bash v1_hwsim_load.sh     = v1_hwsim.sh load: 8 background senders at the swarm's measured formation offsets
#
# Safety (rewritten 12/19 after the first version reloaded the module and took down TIFS's radios):
#   - refuses to start if ANY mac80211_hwsim radio exists in any network namespace (/sys/devices/virtual/
#     mac80211_hwsim lists them all), if wpa_supplicant/hostapd run on an interface, if any TIFS process runs, or
#     if the hwsim lock (/run/lock/hwsim.lock, held shared by TIFS runners) cannot be taken exclusively:
#     wmediumd takes over the whole hwsim medium, so nothing else may use hwsim while this runs;
#   - never reloads the module: our radios are created over netlink (hwsim_nl.py) with DESTROY_RADIO_ON_CLOSE,
#     and disappear when that helper exits; the module and its radios= parameter are left as found;
#   - records the regulatory domain and restores it; checks that 5240 MHz may initiate radiation on our radios
#     (US hint) and that the IBSS link carries pings before any measurement, else aborts.
# Output: ~/twin_sik_runs/v1_hwsim_<mode>_<timestamp>/ (never overwrites an earlier run).
set -uo pipefail
MODE=${1:-idle}
[ "$MODE" = idle ] || [ "$MODE" = load ] || { echo "usage: v1_hwsim.sh idle|load"; exit 2; }
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
U=${SUDO_USER:?run with sudo from your own account}
HOME_U=$(getent passwd "$U" | cut -d: -f6)
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=$HOME_U/twin_sik_runs/v1_hwsim_${MODE}_$(date +%Y%m%dT%H%M%S)
WM_DIR=$HOME_U/twin_sik_runs/wmediumd
WM_COMMIT=717e5d7fcc23eecbc8e32bd897a8fd4b1e3ba640      # bcopeland/wmediumd master, 2021-03-02 (v0.3.1)

# ---- fixed before any run (the same values are in inet/omnetpp.ini; sources in CONSTANTS.md)
DISTANCES="15 26 58 109 201 289"   # m, a -> b: p5 p25 p50 p75 p95 max of the measured mesh pair distances
SIZES="45 85"                      # UDP payload B -> MAC frames of 109 and 149 B (attacker exchange p50, p95)
PING_SIZE=45                       # ICMP payload B -> MAC frame of 109 B
N=1000; GAP=0.1                    # per kind: 1000 samples at 10 Hz (two-sample KS, CONSTANTS.md)
XG=6.31                            # wmediumd PL0 is free space at 2.412 GHz (40.09 dB); +6.31 dB = 46.4 dB
# load mode: b sits at fc4's measured formation offset, the 8 other drones send 8-byte UDP datagrams (72-byte MAC
# frames, the swarm mesh's measured mean) to b, Poisson, each at lambda/8. lambda = U / 214 us (Jardosh et al. 2005
# Eq. 2, 5, 8 at 802.11a 6 Mbit/s); U = midpoints of their three congestion classes.
BG_SIZE=8
LOADS="occ15:87.617 occ57:332.944 occ92:537.383"   # frames/s per sender
# formation offsets (forward, left) m, smoke_twin9 straight legs, median: b = fc4, senders = fc1..fc3, fc5..fc9
B_POS="0.5 0.0"
SENDERS="-20.6,1.1 -19.4,-11.0 20.0,-1.1 -59.8,-20.0 -39.4,-9.3 59.8,20.0 40.0,9.8 19.0,10.1"
BG_S=$(( 100 + 2 * 105 + 30 ))     # background duration s: the probes' 310 s plus margin

mkdir -p "$OUT"
exec > >(tee "$OUT/run.log") 2>&1
echo "== V1 hwsim, mode $MODE, $(date -Is), kernel $(uname -r)"

# ---- preflight: nothing else may use hwsim
fail() { echo "ABORT: $*"; exit 3; }
exec 9>/run/lock/hwsim.lock
flock -n -x 9 || fail "/run/lock/hwsim.lock is held (TIFS runner or rewire_wifi.sh)"
OTHER=$(ls /sys/devices/virtual/mac80211_hwsim/ 2>/dev/null | wc -l)
[ "$OTHER" = 0 ] || fail "$OTHER mac80211_hwsim radios exist (another user, e.g. TIFS): $(ls /sys/devices/virtual/mac80211_hwsim/ | tr '\n' ' ')"
P=$(pgrep -af 'hostapd|wpa_supplicant' | grep -v -- '-u -s -O' || true)   # the system D-Bus service is fine
[ -z "$P" ] || fail "Wi-Fi daemons running: $P"
P=$(pgrep -af '/tifs/|tifs\.' | grep -v "^$$ " || true)
[ -z "$P" ] || fail "TIFS processes running (stop the TIFS campaign first): $P"
pgrep -x wmediumd >/dev/null && fail "a wmediumd is already running"
NR=2; [ "$MODE" = load ] && NR=10
NSS=(); IPS=()
for i in $(seq 0 $((NR - 1))); do NSS+=("v1n$i"); IPS+=("10.99.0.$((i + 1))"); done
for ns in "${NSS[@]}"; do ip netns list | grep -qw "$ns" && fail "netns $ns already exists"; done
lsmod | grep -q '^mac80211_hwsim' || fail "mac80211_hwsim is not loaded (this script does not load or reload it)"
REG0=$(iw reg get | awk '/^global/{g=1} g && /^country/{print $2; exit}' | tr -d ':')
echo "preflight ok: hwsim lock taken, no hwsim radios, no Wi-Fi daemons, no TIFS; global regulatory domain $REG0"

echo "== packages and wmediumd $WM_COMMIT"
apt-get install -y libnl-genl-3-dev libconfig-dev git build-essential pkg-config >/dev/null || fail "apt-get"
if [ ! -x "$WM_DIR/wmediumd/wmediumd" ]; then
  sudo -u "$U" bash -c "rm -rf '$WM_DIR' && git clone -q https://github.com/bcopeland/wmediumd '$WM_DIR' && cd '$WM_DIR' && git checkout -q $WM_COMMIT && make -s -C wmediumd" || fail "wmediumd build"
fi
WM=$WM_DIR/wmediumd/wmediumd
[ -x "$WM" ] || fail "wmediumd did not build"

HOLD=""; WMPID=""
cleanup() {
  [ -n "$WMPID" ] && kill "$WMPID" 2>/dev/null
  pkill -f "$HERE/echo.py" 2>/dev/null
  for ns in "${NSS[@]}"; do ip netns pids $ns 2>/dev/null | xargs -r kill 2>/dev/null; done
  sleep 1
  for ns in "${NSS[@]}"; do ip netns del $ns 2>/dev/null; done
  [ -n "$HOLD" ] && kill "$HOLD" 2>/dev/null && wait "$HOLD" 2>/dev/null   # radios go with the helper
  sleep 1
  NOW=$(iw reg get | awk '/^global/{g=1} g && /^country/{print $2; exit}' | tr -d ':')
  [ "$NOW" = "$REG0" ] || iw reg set "$REG0"
  chown -R "$U":"$U" "$OUT" 2>/dev/null
  echo "restored: our radios removed ($(ls /sys/devices/virtual/mac80211_hwsim/ 2>/dev/null | wc -l) hwsim radios left), netns removed, regulatory domain $(iw reg get | awk '/^global/{g=1} g && /^country/{print $2; exit}')"
}
trap cleanup EXIT

echo "== creating $NR radios over netlink (regulatory hint US: 5240 MHz may initiate radiation)"
python3 "$HERE/hwsim_nl.py" hold $NR US v1phy > "$OUT/radios.txt" 2>&1 &
HOLD=$!
for i in $(seq 1 20); do [ "$(grep -c radio_id "$OUT/radios.txt")" = $NR ] && break; sleep 0.25; done
[ "$(grep -c radio_id "$OUT/radios.txt")" = $NR ] || fail "radio creation: $(cat "$OUT/radios.txt")"
for i in $(seq 0 $((NR - 1))); do
  ip netns add ${NSS[$i]}
  iw phy v1phy$i set netns name ${NSS[$i]} || fail "move v1phy$i"
done
sleep 1
for i in $(seq 0 $((NR - 1))); do
  info=$(ip netns exec ${NSS[$i]} iw phy v1phy$i info | grep -E '\* 5240 MHz')
  echo "v1phy$i: $info"
  [ -n "$info" ] || fail "v1phy$i has no 5240 MHz channel"
  echo "$info" | grep -qiE 'no IR|disabled|radar' && fail "5240 MHz not usable for IBSS on v1phy$i under the current regulatory domain"
done
DEVS=()
for i in $(seq 0 $((NR - 1))); do
  ns=${NSS[$i]}
  dev=$(ip netns exec $ns ls /sys/class/net | grep -v '^lo$' | head -1)
  [ -n "$dev" ] || fail "no interface in $ns"
  DEVS+=("$dev")
  ip netns exec $ns ip link set lo up
  ip netns exec $ns ip link set "$dev" down
  ip netns exec $ns ip link set "$dev" address "42:00:00:00:0$i:00" || fail "address $ns"
  ip netns exec $ns iw dev "$dev" set type ibss || fail "ibss type $ns"
  ip netns exec $ns iw dev "$dev" set power_save off 2>/dev/null
  ip netns exec $ns ip addr add "${IPS[$i]}/24" dev "$dev"
done

wm_cfg() {   # distance -> wmediumd config. Formation frame (forward, left) m: b at B_POS, a at b + (d, 0)
  local d=$1 ids="" pos="" dirs="" pw="" i bx by
  read -r bx by <<< "$B_POS"
  local P=("$(awk -v x="$bx" -v d="$d" 'BEGIN{printf "%.1f", x + d}'),$by" "$bx,$by")
  [ $NR -gt 2 ] && P+=($SENDERS)
  for i in $(seq 0 $((NR - 1))); do
    ids+="${ids:+, }\"42:00:00:00:0$i:00\""
    pos+="${pos:+, }(${P[$i]%,*}, ${P[$i]#*,})"
    dirs+="${dirs:+, }(0.0, 0.0)"; pw+="${pw:+, }20.0"
  done
  printf 'ifaces : { ids = [ %s ]; };\nmodel : { type = "path_loss"; positions = ( %s ); directions = ( %s ); tx_powers = ( %s ); model_name = "log_distance"; path_loss_exp = 2.03; xg = %s; };\n' "$ids" "$pos" "$dirs" "$pw" "$XG"
}

join_all() {
  for i in $(seq 0 $((NR - 1))); do
    local ns=${NSS[$i]} dev=${DEVS[$i]}
    ip netns exec $ns iw dev "$dev" ibss leave 2>/dev/null
    ip netns exec $ns ip link set "$dev" up
    ip netns exec $ns iw dev "$dev" ibss join v1twin 5240 NOHT fixed-freq 02:56:31:00:00:01 basic-rates 6 \
      || fail "ibss join on $ns"
    ip netns exec $ns iw dev "$dev" set bitrates legacy-5 6 || fail "fixed 6 Mbit/s on $ns"
  done
}

measure() {   # dir
  local o=$1 s
  ip netns exec ${NSS[0]} ping -i $GAP -c $N -s $PING_SIZE -W 1 ${IPS[1]} > "$o/ping.txt" 2>&1
  for s in $SIZES; do
    ip netns exec ${NSS[0]} tcpdump -Z root -q -U -i "${DEVS[0]}" --time-stamp-precision=nano -w "$o/udp${s}_tx.pcap" udp and dst port 9000 2>/dev/null &
    local T1=$!
    ip netns exec ${NSS[1]} tcpdump -Z root -q -U -i "${DEVS[1]}" --time-stamp-precision=nano -w "$o/udp${s}_rx.pcap" udp and dst port 9000 2>/dev/null &
    local T2=$!
    sleep 1
    ip netns exec ${NSS[1]} python3 "$HERE/echo.py" recv 9000 "$o/udp${s}.json" &
    local R=$!
    sleep 0.5
    ip netns exec ${NSS[0]} python3 "$HERE/echo.py" send ${IPS[1]} 9000 "$s" $N $GAP
    wait $R
    kill -INT $T1 $T2; wait $T1 $T2 2>/dev/null
  done
}

run_distance() {   # level-dir distance [rate per sender]
  local base=$1 d=$2 rate=${3:-} o
  o=$base/${d}m; mkdir -p "$o"
  wm_cfg "$d" > "$o/wmediumd.cfg"
  "$WM" -c "$o/wmediumd.cfg" > "$o/wmediumd.log" 2>&1 &
  WMPID=$!
  sleep 1
  kill -0 $WMPID 2>/dev/null || fail "wmediumd exited: $(cat "$o/wmediumd.log")"
  join_all
  sleep 3
  # link check before measuring: at least 2 of 5 pings must come back, else abort the whole run
  local ok
  ok=$(ip netns exec ${NSS[0]} ping -c 5 -i 0.2 -W 1 ${IPS[1]} 2>/dev/null | grep -c 'bytes from')
  echo "   $d m: link check $ok/5 replies"
  [ "$ok" -ge 2 ] || fail "IBSS link a-b did not form at $d m ($(ip netns exec ${NSS[0]} iw dev ${DEVS[0]} link | head -3 | tr '\n' ' '))"
  local BGS=() SK="" i
  if [ -n "$rate" ]; then
    ip netns exec ${NSS[1]} python3 "$HERE/echo.py" sink 9100 "$o/bg_sink.json" &
    SK=$!
    for i in $(seq 2 $((NR - 1))); do
      ip netns exec ${NSS[$i]} python3 "$HERE/echo.py" poisson ${IPS[1]} 9100 $BG_SIZE "$rate" $BG_S $((d * 100 + i)) "$o/bg_sent_$i.json" &
      BGS+=($!)
    done
    sleep 2
  fi
  measure "$o"
  if [ -n "$rate" ]; then kill "${BGS[@]}" 2>/dev/null; wait "${BGS[@]}" 2>/dev/null; wait $SK 2>/dev/null; fi
  kill $WMPID; wait $WMPID 2>/dev/null; WMPID=""
}

if [ "$MODE" = idle ]; then
  for d in $DISTANCES; do echo "== $d m"; run_distance "$OUT" "$d"; done
else
  for lv in $LOADS; do
    name=${lv%%:*}; rate=${lv#*:}
    echo "== load $name ($rate frames/s per sender, 8 senders)"
    for d in $DISTANCES; do echo "== $name $d m"; run_distance "$OUT/$name" "$d" "$rate"; done
  done
fi
echo "done: $OUT"
