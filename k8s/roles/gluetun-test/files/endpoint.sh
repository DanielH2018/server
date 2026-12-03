#!/bin/sh
# Bring up a throwaway WireGuard endpoint for the gluetun test pod, then idle.
#
# Generates a fresh server and client keypair on every start, so no key lives in the repo or in
# SOPS. Writes the client's wg-quick config to /shared/wg0.conf, which endpoint_ctl.py serves to
# the test pod. Tunnel traffic is NATed out eth0; the pod and Service CIDRs and the LAN are
# dropped, so a peer reaches only the internet.
#
# Usage: endpoint.sh (no arguments). Environment: POD_IP (required, the address the client dials),
# BLOCKED_CIDRS (required, space-separated CIDRs tunnel traffic must not reach).
set -eu

for arg in "$@"; do
  case "$arg" in
    -h | --help) awk 'NR > 1 && /^#/ { print; next } NR > 1 { exit }' "$0"; exit 0 ;;
  esac
done

: "${POD_IP:?POD_IP is unset}"
: "${BLOCKED_CIDRS:?BLOCKED_CIDRS is unset}"

umask 077
keys=/run/wg-keys
mkdir -p "$keys"
wg genkey > "$keys/server.key"
wg pubkey < "$keys/server.key" > "$keys/server.pub"
wg genkey > "$keys/client.key"
wg pubkey < "$keys/client.key" > "$keys/client.pub"

ip link del wg0 2>/dev/null || true
ip link add wg0 type wireguard
wg set wg0 listen-port 51820 private-key "$keys/server.key" \
  peer "$(cat "$keys/client.pub")" allowed-ips 10.99.0.2/32
ip addr add 10.99.0.1/24 dev wg0
ip link set wg0 up

for cidr in $BLOCKED_CIDRS; do
  iptables -I FORWARD 1 -i wg0 -d "$cidr" -j DROP
done
iptables -t nat -A POSTROUTING -s 10.99.0.0/24 -o eth0 -j MASQUERADE

cat > /shared/wg0.conf <<EOF
[Interface]
PrivateKey = $(cat "$keys/client.key")
Address = 10.99.0.2/32

[Peer]
PublicKey = $(cat "$keys/server.pub")
Endpoint = ${POD_IP}:51820
AllowedIPs = 0.0.0.0/0
PersistentKeepalive = 15
EOF
chmod 0644 /shared/wg0.conf

echo "[endpoint] wg0 up on ${POD_IP}:51820; client config written"
exec sleep infinity
