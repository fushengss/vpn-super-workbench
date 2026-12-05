#!/bin/bash
# Switch an already authenticated upstream GUI container into background mode.
# Park ONLY the top-level GUI supervisor: resuming it would kill VPN daemons.
set -euo pipefail
export DISPLAY=:1
state=/run/multi-vpn-ui
mkdir -p "$state"
exec 9>"$state/lock"
flock -n 9 || { echo 'Another desktop operation is running.' >&2; exit 1; }
eval "$(vpn-config.sh)"

stop_named() { pkill -"$1" -x "$2" || [ "$?" -eq 1 ]; }
stop_pattern() { pkill -TERM -f "$1" || [ "$?" -eq 1 ]; }
valid_supervisor() {
    [ -s "$state/supervisor" ] || return 1
    read -r supervisor born < "$state/supervisor"
    [ -r "/proc/$supervisor/stat" ] || return 1
    [ "$(awk '{print $22}' "/proc/$supervisor/stat")" = "$born" ] || return 1
    [ "$(cat "/proc/$supervisor/comm")" = start-sangfor.s ]
}

case "${1:-}" in
    off)
        # Reassert the guard after login in case the client changed firewall rules.
        if [ -x /usr/local/bin/vpn-guard.sh ]; then vpn-guard.sh; fi
        # Require an existing tunnel; this is not a substitute for successful login.
        ip -4 addr show dev "$VPN_TUN" | grep -q 'inet ' || {
            echo 'No VPN tunnel address; log in before closing the desktop.' >&2; exit 1;
        }
        if ! valid_supervisor; then
            supervisor=$(pgrep -P 1 -f '^/bin/bash /usr/local/bin/start-sangfor.sh$')
            [[ "$supervisor" =~ ^[0-9]+$ ]] || { echo 'Cannot identify GUI supervisor.' >&2; exit 1; }
            printf '%s %s\n' "$supervisor" "$(awk '{print $22}' "/proc/$supervisor/stat")" > "$state/supervisor"
        fi
        kill -STOP "$supervisor"
        for attempt in {1..30}; do
            [[ $(awk '{print $3}' "/proc/$supervisor/stat") = T ]] && break
            sleep 0.1
        done
        [[ $(awk '{print $3}' "/proc/$supervisor/stat") = T ]] || {
            echo 'Supervisor did not pause; desktop left untouched.' >&2; exit 1;
        }
        # SIGKILL avoids GUI exit handlers that could explicitly log out the VPN.
        # Kill only GUI executable names, never Agent, tunnel or proxy processes.
        case "$_VPN_TYPE" in
            EC_GUI) stop_named KILL EasyConnect ;;
            ATRUST) stop_named KILL aTrustTray; stop_named KILL aTrustTray2 ;;
            *) echo 'Unsupported VPN type.' >&2; exit 1 ;;
        esac
        stop_named TERM chromium
        stop_named TERM Xtigervnc
        stop_named TERM stalonetray
        stop_pattern '^websockify .*127\.0\.0\.1:8082'
        stop_pattern '^busybox httpd .*127\.0\.0\.1:8081'
        stop_pattern '^tinyproxy -c /etc/tinyproxy-novnc\.conf$'
        stop_named TERM easy-novnc
        touch "$state/headless"
        echo 'Desktop stopped; VPN daemons and proxies retained.'
        ;;
    on)
        if ! [ -e "$state/headless" ]; then
            echo 'Desktop is already enabled.'; exit 0
        fi
        valid_supervisor || { echo 'Supervisor state changed; restart this container to recover.' >&2; exit 1; }
        # Never resume the parked supervisor: its next step tears down the tunnel.
        tigervncserver :1 -geometry "${VNC_SIZE:-1110x620}" -localhost no \
            -passwd /root/.vnc/passwd -xstartup flwm 9>&-
        if command -v stalonetray >/dev/null; then
            setsid stalonetray -f 0 </dev/null >"$state/tray.log" 2>&1 9>&- &
        fi
        if [ -n "${USE_NOVNC:-}" ]; then
            setsid novnc </dev/null >"$state/novnc.log" 2>&1 9>&- &
        fi
        if [ "$_VPN_TYPE" = EC_GUI ]; then
            # EasyConnect cannot reliably reattach a new GUI to the old agent.
            # Resume the ORIGINAL login loop instead; this deliberately reconnects.
            kill -CONT "$supervisor"
            rm -f "$state/supervisor"
            echo 'EasyConnect login flow restarted; reauthentication may be required.'
        else
            # aTrust supports reopening its frontend while retaining its agent.
            setsid bash -c 'eval "$(vpn-config.sh)"; vpn_ui' \
                </dev/null >"$state/frontend.log" 2>&1 9>&- &
            echo 'aTrust desktop restored; VPN daemons were not restarted.'
        fi
        rm -f "$state/headless"
        ;;
    status)
        if [ -e "$state/headless" ]; then echo 'background'; else echo 'desktop'; fi
        ;;
    *) echo 'Usage: vpn-ui.sh {off|on|status}' >&2; exit 2 ;;
esac
