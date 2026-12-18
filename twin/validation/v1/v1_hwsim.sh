#!/bin/bash
# V1 network validation, Linux side (spec section 6): the real Linux 802.11 stack (mac80211 + mac80211_hwsim) with
# wmediumd as the medium, two radios in two network namespaces, at the distances and traffic fixed below. The INET
# side runs the same pair, positions and traffic (twin/validation/v1/inet, no root). hdsim/eval/twin_validation.py
# v1_network compares them (pass: KS < 0.1 and median within 10 % at every distance; no tuning after seeing it).
#
# Run once, as:   sudo bash v1_hwsim.sh
# It needs root for: apt packages, reloading mac80211_hwsim with 2 radios, the regulatory domain (IBSS on 5240 MHz
# is not allowed under the world domain 00), network namespaces, and wmediumd (hwsim netlink). It touches nothing
# else: no Docker, no TAPs of the twin, no Ollama. At the end it restores hwsim to 0 radios and the domain to 00.
# Results: ~/twin_sik_runs/v1_hwsim/<distance>m_*.json (owned by the calling user).
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
U=${SUDO_USER:?run with sudo from your own account}
HOME_U=$(getent passwd "$U" | cut -d: -f6)
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=$HOME_U/twin_sik_runs/v1_hwsim
WM_DIR=$HOME_U/twin_sik_runs/wmediumd
WM_COMMIT=717e5d7fcc23eecbc8e32bd897a8fd4b1e3ba640      # bcopeland/wmediumd master, 2021-03-02 (v0.3.1)

# ---- fixed before any run (also in the INET config): distances, traffic, channel
DISTANCES="10 50 100 200 300 400 500"   # m, one hop, same plane
SIZES="37 280"                          # UDP payload B: a PARAM_VALUE frame (25+12) and the largest MAVLink v2 frame
N=300; GAP=0.1                          # per size: 300 datagrams at 10 Hz
PINGS=300                               # ICMP echo, 56 B, 10 Hz
# Channel, identical to the INET V1 run: log-distance, PL(1 m) 46.4 dB, exponent 2.03, 20 dBm, noise -91 dBm,
# no fading (V1 compares the stacks on one deterministic channel; the twin's Nakagami fading is not in wmediumd).
# wmediumd computes PL0 at a fixed 2.412 GHz (config.c calc_path_loss_log_distance: 40.09 dB at 1 m), so its xg
# carries the difference to 46.4 dB.
XG=6.31

echo "== packages (libnl-genl-3-dev, libconfig-dev for wmediumd)"
apt-get install -y libnl-genl-3-dev libconfig-dev git build-essential pkg-config >/dev/null

echo "== wmediumd $WM_COMMIT (built as $U)"
if [ ! -x "$WM_DIR/wmediumd/wmediumd" ]; then
  sudo -u "$U" bash -c "rm -rf '$WM_DIR' && git clone -q https://github.com/bcopeland/wmediumd '$WM_DIR' && cd '$WM_DIR' && git checkout -q $WM_COMMIT && make -s -C wmediumd"
fi
WM=$WM_DIR/wmediumd/wmediumd
[ -x "$WM" ] || { echo "wmediumd did not build"; exit 1; }

cleanup() {
  pkill -f "$WM -c" 2>/dev/null || true
  ip netns del v1a 2>/dev/null || true
  ip netns del v1b 2>/dev/null || true
  sleep 1
  modprobe -r mac80211_hwsim 2>/dev/null || true
  modprobe mac80211_hwsim radios=0 || true
  iw reg set 00 || true
  chown -R "$U":"$U" "$OUT" 2>/dev/null || true
  echo "restored: hwsim 0 radios, regulatory domain 00, namespaces removed"
}
trap cleanup EXIT

mkdir -p "$OUT"
echo "== hwsim: 2 radios, regulatory domain US (IBSS on 5240 MHz)"
modprobe -r mac80211_hwsim
modprobe mac80211_hwsim radios=2
iw reg set US
sleep 1
PHYS=($(ls /sys/class/ieee80211/))
[ ${#PHYS[@]} = 2 ] || { echo "expected 2 hwsim phys, got: ${PHYS[*]}"; exit 1; }
ip netns add v1a; ip netns add v1b
iw phy "${PHYS[0]}" set netns name v1a
iw phy "${PHYS[1]}" set netns name v1b

setup_ns() {   # ns, index, ip
  local ns=$1 i=$2 ip=$3 dev
  dev=$(ip netns exec "$ns" ls /sys/class/net | grep -v '^lo$' | head -1)
  ip netns exec "$ns" ip link set lo up
  ip netns exec "$ns" ip link set "$dev" down
  ip netns exec "$ns" ip link set "$dev" address "42:00:00:00:0$i:00"
  ip netns exec "$ns" iw dev "$dev" set type ibss
  ip netns exec "$ns" iw dev "$dev" set power_save off 2>/dev/null || true
  ip netns exec "$ns" ip link set "$dev" up
  ip netns exec "$ns" iw dev "$dev" ibss join v1twin 5240 NOHT fixed-freq 02:56:31:00:00:01 basic-rates 6
  ip netns exec "$ns" iw dev "$dev" set bitrates legacy-5 6            # 802.11a 6 Mbit/s fixed, as the twin
  ip netns exec "$ns" ip addr add "$ip/24" dev "$dev"
  echo "$dev"
}

for d in $DISTANCES; do
  echo "== distance $d m"
  cat > "$OUT/wmediumd_${d}m.cfg" <<EOF
ifaces : { ids = [ "42:00:00:00:00:00", "42:00:00:00:01:00" ]; };
model :
{
  type = "path_loss";
  positions = ( (0.0, 0.0), ($d.0, 0.0) );
  directions = ( (0.0, 0.0), (0.0, 0.0) );
  tx_powers = (20.0, 20.0);
  model_name = "log_distance";
  path_loss_exp = 2.03;
  xg = $XG;
};
EOF
  "$WM" -c "$OUT/wmediumd_${d}m.cfg" > "$OUT/wmediumd_${d}m.log" 2>&1 &
  WMPID=$!
  sleep 1
  DA=$(setup_ns v1a 0 10.99.0.1 | tail -1)
  DB=$(setup_ns v1b 1 10.99.0.2 | tail -1)
  sleep 3                                                    # IBSS merge
  ip netns exec v1a ping -c 3 -W 1 10.99.0.2 >/dev/null 2>&1 || echo "   (no reply to the first pings at $d m)"
  ip netns exec v1a ping -i 0.1 -c $PINGS -s 56 -W 1 10.99.0.2 > "$OUT/${d}m_ping.txt" 2>&1 || true
  for s in $SIZES; do
    # Kernel timestamps at both radios' interfaces (one host clock): the one-way delay without Python's socket
    # overhead, which INET's app-to-app delay does not have. echo.py's own app-level delay is kept beside it.
    ip netns exec v1a tcpdump -Z root -q -U -i "$DA" --time-stamp-precision=nano -w "$OUT/${d}m_udp${s}_tx.pcap" \
        udp and dst port 9000 2>/dev/null &
    T1=$!
    ip netns exec v1b tcpdump -Z root -q -U -i "$DB" --time-stamp-precision=nano -w "$OUT/${d}m_udp${s}_rx.pcap" \
        udp and dst port 9000 2>/dev/null &
    T2=$!
    sleep 1
    ip netns exec v1b python3 "$HERE/echo.py" recv 9000 "$OUT/${d}m_udp${s}.json" &
    RPID=$!
    sleep 0.5
    ip netns exec v1a python3 "$HERE/echo.py" send 10.99.0.2 9000 "$s" $N $GAP
    wait $RPID                                               # the receiver stops 15 s after the last datagram
    kill -INT $T1 $T2; wait $T1 $T2 2>/dev/null || true
  done
  kill $WMPID; wait $WMPID 2>/dev/null || true
  for ns in v1a v1b; do
    dev=$(ip netns exec $ns ls /sys/class/net | grep -v '^lo$' | head -1)
    ip netns exec $ns iw dev "$dev" ibss leave 2>/dev/null || true
    ip netns exec $ns ip addr flush dev "$dev"
  done
done
uname -r > "$OUT/kernel.txt"
echo "done: $OUT"
