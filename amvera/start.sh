#!/bin/bash
set -euo pipefail

if [[ $(id -u) == 0 ]]; then
    mkdir -p /app/instance
    chown postal:postal /app/instance
    chmod 700 /app/instance
    find /app/instance -maxdepth 1 -type f -name 'post_offices.sqlite3*' \
        -exec chown postal:postal {} +
    exec gosu postal "$0" "$@"
fi

if [[ ! -w /app/instance ]]; then
    echo "MailHack: /app/instance must be writable by the application user." >&2
    exit 1
fi

if [[ -n ${MAILHACK_BOOTSTRAP_ADMIN:-} ]]; then
    python /app/amvera_bootstrap.py
    unset MAILHACK_BOOTSTRAP_ADMIN
fi

pids=()
cleanup() {
    kill -TERM "${pids[@]}" 2>/dev/null || true
    wait "${pids[@]}" 2>/dev/null || true
}
trap cleanup EXIT
trap 'exit 0' TERM INT

# Relay access logs through a FIFO so Nginx can run as postal even when
# the container runtime owns the inherited stdout descriptor.
access_log=/tmp/mailhack-nginx-access.log
if [[ ! -p $access_log ]]; then
    mkfifo -m 600 "$access_log"
fi
cat "$access_log" &
pids+=("$!")

waitress-serve --listen=127.0.0.1:8001 --call app:create_app &
pids+=("$!")
streamlit run dashboard.py --server.address=127.0.0.1 --server.port=8501 \
    --server.baseUrlPath=analytics --server.headless=true --browser.gatherUsageStats=false &
pids+=("$!")
nginx -c /etc/nginx/mailhack-main.conf -g 'daemon off;' &
pids+=("$!")

status=0
wait -n "${pids[@]}" || status=$?
echo "MailHack: a service exited with status $status." >&2
exit "$((status == 0 ? 1 : status))"
