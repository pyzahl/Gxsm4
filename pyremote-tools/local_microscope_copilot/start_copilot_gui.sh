#!/usr/bin/env bash
# Start / stop / status the microscope copilot Gradio GUI as used on ltncafm:
#   LIVE gxsm4 mode, 0.0.0.0:7870, HTTPS (grafana cert), login required.
# The password is read by the GUI from .microscope_gui_password (mode 600,
# git-ignored) -- it never appears on a command line or in shell history.
#
#   ./start_copilot_gui.sh            # start (default)
#   ./start_copilot_gui.sh stop|restart|status
#   ./start_copilot_gui.sh start --dry-run     # no --live
#
# Override via env: COPILOT_HOST, COPILOT_PORT, COPILOT_USER, COPILOT_CERT, COPILOT_KEY
set -euo pipefail

cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

HOST="${COPILOT_HOST:-0.0.0.0}"
PORT="${COPILOT_PORT:-7870}"
USER_NAME="${COPILOT_USER:-microscope}"
CERT="${COPILOT_CERT:-/etc/grafana/ltncafm_cfn_bnl_gov.pem}"
KEY="${COPILOT_KEY:-/etc/grafana/ltncafm_cfn_bnl_gov_privkey.key}"
PWFILE=".microscope_gui_password"
PY=".venv/bin/python"
APP="microscope_gradio_gui.py"
LOG="logs/gradio.log"

cmd="${1:-start}"; shift || true
LIVE=(--live)
[[ "${1:-}" == "--dry-run" ]] && LIVE=()

running_pids() { pgrep -f "python ${APP}" || true; }

status() {
    local p; p="$(running_pids)"
    if [[ -n "$p" ]]; then
        echo "copilot GUI running: pid(s) $(echo $p)"
        pgrep -af "python ${APP}" | sed 's/^/  /'
        if curl -k -fsS --max-time 3 -o /dev/null "https://127.0.0.1:${PORT}/"; then
            echo "  https://$(hostname -f):${PORT}/ answers"
        else
            echo "  (port ${PORT} not answering yet)"
        fi
    else
        echo "copilot GUI not running"
    fi
}

start() {
    if [[ -n "$(running_pids)" ]]; then
        echo "already running:"; status; exit 0
    fi
    [[ -x "$PY" ]]      || { echo "missing venv python: $PY"; exit 1; }
    [[ -s "$PWFILE" ]]  || { echo "missing password file: $PWFILE (create it, chmod 600)"; exit 1; }
    [[ "$(stat -c %a "$PWFILE")" == "600" ]] || chmod 600 "$PWFILE"
    [[ -r "$CERT" && -r "$KEY" ]] || { echo "cert/key not readable (need group grafana): $CERT $KEY"; exit 1; }
    mkdir -p logs .run
    echo "=== $(date '+%F %T') start ${LIVE[*]:-dry-run} ${HOST}:${PORT} user=${USER_NAME}" >> "$LOG"
    setsid -f "$PY" "$APP" "${LIVE[@]}" \
        --host "$HOST" --port "$PORT" \
        --https --ssl-certfile "$CERT" --ssl-keyfile "$KEY" \
        --auth-user "$USER_NAME" --auth-password-file "$PWFILE" --require-auth \
        >> "$LOG" 2>&1 < /dev/null
    for _ in $(seq 1 30); do
        sleep 1
        curl -k -fs --max-time 2 -o /dev/null "https://127.0.0.1:${PORT}/" && break
    done
    pgrep -af "python ${APP}" > .run/gradio.pgrep || true
    status
}

stop() {
    local p; p="$(running_pids)"
    [[ -z "$p" ]] && { echo "not running"; return 0; }
    echo "stopping pid(s) $(echo $p)"
    kill $p
    for _ in $(seq 1 10); do sleep 1; [[ -z "$(running_pids)" ]] && break; done
    [[ -n "$(running_pids)" ]] && echo "still running -- check manually" || echo "stopped"
}

case "$cmd" in
    start)   start ;;
    stop)    stop ;;
    restart) stop; start ;;
    status)  status ;;
    *) sed -n '2,12p' "$0"; exit 2 ;;
esac
