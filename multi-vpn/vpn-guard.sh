#!/bin/bash
# Prevent a disconnected VPN's traffic looping through the host's TUN proxy.
set -euo pipefail
eval "$(vpn-config.sh)"
for subnet in ${VPN_SUBNETS:-}; do
    if ! iptables -C OUTPUT -d "$subnet" '!' -o "$VPN_TUN" -j REJECT 2>/dev/null; then
        iptables -I OUTPUT 1 -d "$subnet" '!' -o "$VPN_TUN" -j REJECT
    fi
done
