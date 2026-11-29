#!/usr/bin/env bash
# Liga/desliga o roteamento de áudio que acompanha a hospedagem.
set -euo pipefail
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
case "${1:-start}" in
    start) systemctl --user start lowlat-audio-session.service ;;
    stop) systemctl --user stop lowlat-audio-session.service ;;
    status) systemctl --user status lowlat-audio-session.service --no-pager ;;
    *) echo "Usage: $0 {start|stop|status}" >&2; exit 2 ;;
esac
