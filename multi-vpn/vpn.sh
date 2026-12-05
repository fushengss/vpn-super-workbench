#!/bin/sh
set -eu
TASK_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$TASK_DIR/.."

if [ "${1:-}" = init ]; then
    umask 077
    touch "$TASK_DIR/.env"
    for key in EC_VNC_PASSWORD ATRUST_VNC_PASSWORD EC2_VNC_PASSWORD; do
        if ! grep -q "^${key}=" "$TASK_DIR/.env"; then
            printf '\n%s=%s\n' "$key" "$(openssl rand -hex 4)" >> "$TASK_DIR/.env"
        fi
    done
    if [ ! -f "$TASK_DIR/config.yaml" ]; then
        cp "$TASK_DIR/config.example.yaml" "$TASK_DIR/config.yaml"
    fi
    if [ ! -f "$TASK_DIR/host-tun.yaml" ]; then
        cp "$TASK_DIR/host-tun.example.yaml" "$TASK_DIR/host-tun.yaml"
    fi
    printf 'Initialized. VNC passwords: %s/.env\n' "$TASK_DIR"
    exit 0
fi

if [ ! -f "$TASK_DIR/.env" ] || [ ! -f "$TASK_DIR/config.yaml" ]; then
    echo 'Run ./multi-vpn/vpn.sh init first.' >&2
    exit 1
fi
compose() {
    docker compose --env-file "$TASK_DIR/.env" -f compose.multi-vpn.yml "$@"
}
case "${1:-}" in
    up) compose up -d --build ;;
    up-clients) compose up -d --build easyconnect atrust easyconnect2 ;;
    up-client)
        case "${2:-}" in
            easyconnect|atrust|easyconnect2) compose up -d --no-deps "$2" ;;
            *) echo 'Usage: ./multi-vpn/vpn.sh up-client {easyconnect|atrust|easyconnect2}' >&2; exit 2 ;;
        esac
        ;;
    down) compose down ;;
    status) compose ps ;;
    logs) shift; compose logs --tail 100 "$@" ;;
    check) compose config -q; compose run --rm --no-deps router -t ;;
    reload) compose run --rm --no-deps router -t; compose restart router ;;
    headless|desktop|ui-status)
        operation=$1
        case "${2:-all}" in
            easyconnect|atrust|easyconnect2) targets=$2 ;;
            all) targets='easyconnect atrust easyconnect2' ;;
            *) echo 'Service must be easyconnect, atrust or easyconnect2.' >&2; exit 2 ;;
        esac
        case "$operation" in headless) action=off ;; desktop) action=on ;; ui-status) action=status ;; esac
        for service in $targets; do
            # Also supports already-running images without a rebuild/re-login.
            compose cp "$TASK_DIR/vpn-ui.sh" "$service:/usr/local/bin/vpn-ui.sh"
            compose exec -T "$service" bash /usr/local/bin/vpn-ui.sh "$action"
        done
        ;;
    browser)
        case "${2:-}" in
            easyconnect|atrust|easyconnect2) ;;
            *) echo 'Usage: ./multi-vpn/vpn.sh browser {easyconnect|atrust|easyconnect2} [URL]' >&2; exit 2 ;;
        esac
        "$TASK_DIR/vpn.sh" desktop "$2"
        compose exec -d -e DISPLAY=:1 "$2" chromium --no-sandbox --new-window "${3:-about:blank}"
        ;;
    slim)
        case "${2:-all}" in
            easyconnect|atrust|easyconnect2) targets=$2 ;;
            all) targets='easyconnect atrust easyconnect2' ;;
            *) echo 'Usage: ./multi-vpn/vpn.sh slim [easyconnect|atrust|easyconnect2]' >&2; exit 2 ;;
        esac
        running=$(compose ps --status running --services)
        for service in $targets; do
            if printf '%s\n' "$running" | grep -qx "$service"; then
                compose exec -T "$service" sh -c 'pkill -TERM -x chromium || [ "$?" -eq 1 ]'
                echo "Chromium stopped in $service; VPN client left running."
            else
                echo "$service is not running; skipped."
            fi
        done
        echo 'To open a browser again: ./multi-vpn/vpn.sh browser {easyconnect|atrust|easyconnect2}'
        ;;
    *) echo 'Usage: ./multi-vpn/vpn.sh {init|up|up-clients|up-client SERVICE|down|status|logs [service]|check|reload|browser SERVICE [URL]|slim [SERVICE]|headless [SERVICE]|desktop [SERVICE]|ui-status [SERVICE]}' >&2; exit 2 ;;
esac
