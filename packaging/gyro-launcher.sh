#!/usr/bin/env bash
set -euo pipefail

APP_DIR="/opt/gyro"
VENV_PY="${APP_DIR}/.venv/bin/python"
APP_ENTRY="${APP_DIR}/app.py"

if [ -d "${HOME}/.config/cipherdrop" ]; then
    CONFIG_DIR="${HOME}/.config/cipherdrop"
else
    CONFIG_DIR="${HOME}/.config/gyro"
fi
mkdir -p "${CONFIG_DIR}"

read_port_from_env() {
    local f="$1"
    [ -f "$f" ] || return 1
    local val
    val="$(grep -E '^[[:space:]]*PORT[[:space:]]*=' "$f" | tail -n 1 | sed -E 's/^[[:space:]]*PORT[[:space:]]*=[[:space:]]*//; s/[[:space:]]+$//; s/^["'\'']//; s/["'\'']$//' || true)"
    if [ -n "$val" ] && [[ "$val" =~ ^[0-9]+$ ]]; then
        echo "$val"
        return 0
    fi
    return 1
}

if [ -z "${PORT:-}" ]; then
    PORT="$(read_port_from_env "${HOME}/.config/gyro/.env" \
        || read_port_from_env "${HOME}/.config/cipherdrop/.env" \
        || read_port_from_env "/etc/gyro/gyro.env" \
        || echo "5006")"
fi

PID_FILE="${CONFIG_DIR}/gyro.pid"
LOG_FILE="${LOG_FILE:-${CONFIG_DIR}/gyro.log}"
URL="http://127.0.0.1:${PORT}"

is_healthy() {
    curl -fsS --max-time 1 "${URL}/api/health" >/dev/null 2>&1
}

usage() {
    cat <<'EOF'
Kullanım / Usage:
  gyro              Arka planda başlatır ve tarayıcıda açar / Start and open in browser
  gyro --no-open    Arka planda başlatır (tarayıcı açmaz) / Start without opening browser
  gyro --server     Ön planda sunucu olarak çalıştırır / Run in foreground
  gyro --status     Çalışma durumunu gösterir / Check status
  gyro --stop       Çalışan Gyro sürecini durdurur / Stop running instance
  gyro --help       Bu yardım mesajını gösterir / Show help
EOF
}

cmd="${1:-}"
case "$cmd" in
    --help|-h|help)
        usage
        exit 0
        ;;
    --server|serve)
        cd "${APP_DIR}"
        exec "${VENV_PY}" "${APP_ENTRY}"
        ;;
    --status|status)
        if is_healthy; then
            echo "Gyro çalışıyor: ${URL}"
            exit 0
        else
            echo "Gyro çalışmıyor."
            exit 1
        fi
        ;;
    --stop|stop)
        stopped=0
        if [ -f "${PID_FILE}" ]; then
            pid="$(cat "${PID_FILE}" 2>/dev/null || true)"
            if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
                cmdline="$(ps -p "$pid" -o args= 2>/dev/null || true)"
                if [[ "$cmdline" == *"${APP_ENTRY}"* ]]; then
                    kill "$pid" 2>/dev/null || true
                    stopped=1
                fi
            fi
            rm -f "${PID_FILE}"
        fi
        if pkill -u "$(id -u)" -f "${APP_ENTRY}" 2>/dev/null; then
            stopped=1
        fi
        if [ "$stopped" -eq 1 ]; then
            echo "Gyro durduruldu."
        else
            echo "Çalışan Gyro süreci bulunamadı."
        fi
        exit 0
        ;;
    ""|--no-open)
        NO_OPEN=0
        [ "$cmd" = "--no-open" ] && NO_OPEN=1

        if ! is_healthy; then
            (
                cd "${APP_DIR}"
                setsid "${VENV_PY}" "${APP_ENTRY}" >>"${LOG_FILE}" 2>&1 </dev/null &
                echo $! >"${PID_FILE}"
            )
            ready=0
            for _ in $(seq 1 40); do
                if is_healthy; then
                    ready=1
                    break
                fi
                sleep 0.25
            done
            if [ "$ready" -ne 1 ]; then
                echo "Gyro başlatılamadı. Log dosyası: ${LOG_FILE}" >&2
                exit 1
            fi
        fi

        if [ "$NO_OPEN" -eq 0 ]; then
            nohup xdg-open "${URL}" >/dev/null 2>&1 </dev/null &
        fi
        exit 0
        ;;
    *)
        echo "Bilinmeyen seçenek: $cmd" >&2
        usage >&2
        exit 2
        ;;
esac
