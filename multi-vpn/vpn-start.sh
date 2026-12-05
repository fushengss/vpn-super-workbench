#!/bin/bash
set -euo pipefail
eval "$(detect-iptables.sh)"
vpn-guard.sh
exec start.sh
