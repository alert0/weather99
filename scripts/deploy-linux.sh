#!/usr/bin/env bash
# Ubuntu 24.04 / Debian 12+, run from a checkout at /opt/weather99.
set -Eeuo pipefail
trap 'echo "Deployment failed at line $LINENO. Inspect systemctl status and journalctl; see doc/deployment.md." >&2' ERR

PUBLIC_HOST="${1:-140.245.67.35}"
PUBLIC_PORT="${2:-80}"
if [[ ! "$PUBLIC_PORT" =~ ^[0-9]{1,5}$ ]] || (( 10#$PUBLIC_PORT < 1 || 10#$PUBLIC_PORT > 65535 )); then
    echo "Port must be between 1 and 65535." >&2
    exit 2
fi
PUBLIC_PORT="$((10#$PUBLIC_PORT))"
if [[ ! "$PUBLIC_HOST" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*$ ]]; then
    echo "Usage: sudo bash scripts/deploy-linux.sh [IPv4-or-hostname] [port]" >&2
    exit 2
fi
if [[ "$EUID" -ne 0 ]]; then
    echo "Run with sudo from /opt/weather99." >&2
    exit 2
fi
APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
if [[ "$APP_DIR" != /opt/weather99 ]]; then
    echo "Place the checkout at /opt/weather99 before deploying (current: $APP_DIR)." >&2
    exit 2
fi
cd "$APP_DIR"
# The favorite Buy-NO strategy uses its own ledger so the legacy account and
# its risk counters stay intact. Override with RUN_DIR=... if needed.
RUN_DIR="${RUN_DIR:-/opt/weather99/runtime/paper-favorite}"
command -v systemctl >/dev/null
command -v apt-get >/dev/null
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3 python3-venv nginx curl ca-certificates git
python3 -c 'import sys; assert sys.version_info >= (3, 11), "Python 3.11+ required"'
git submodule update --init --recursive
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[qweather-jwt]'

if ! id weather99 >/dev/null 2>&1; then
    useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin weather99
fi
install -d -o weather99 -g weather99 -m 0750 runtime
chown -R weather99:weather99 runtime
if [[ ! -f /etc/weather99.env ]]; then
    install -m 0600 /dev/null /etc/weather99.env
    cat > /etc/weather99.env <<'ENV'
# systemd EnvironmentFile syntax; no export. Empty means direct connections.
WEATHER99_PROXY_URL=
# QWEATHER_API_HOST=your-api-host.qweatherapi.com
# QWEATHER_API_KEY=your-api-key
ENV
fi

for component in web paper; do
    if [[ "$component" == web ]]; then
        arguments="web --port 8765 --run-dir $RUN_DIR"
    else
        arguments="paper run --run-dir $RUN_DIR"
    fi
    cat > "/etc/systemd/system/weather99-${component}.service" <<UNIT
[Unit]
Description=Weather99 ${component}
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=weather99
Group=weather99
WorkingDirectory=/opt/weather99
EnvironmentFile=/etc/weather99.env
Environment=PYTHONUNBUFFERED=1
ExecStart=/opt/weather99/.venv/bin/python -m weather99 ${arguments}
Restart=on-failure
RestartSec=5
TimeoutStopSec=120
UMask=0027
NoNewPrivileges=true
PrivateTmp=true
ProtectHome=true
ProtectSystem=strict
ReadWritePaths=/opt/weather99/runtime

[Install]
WantedBy=multi-user.target
UNIT
done

cat > /etc/nginx/sites-available/weather99 <<NGINX
server {
    listen ${PUBLIC_PORT};
    listen [::]:${PUBLIC_PORT};
    server_name ${PUBLIC_HOST};

    location / {
        proxy_pass http://127.0.0.1:8765;
        # Required by the application's local Host allowlist.
        proxy_set_header Host 127.0.0.1:8765;
        proxy_connect_timeout 5s;
        proxy_read_timeout 30s;
    }
}
NGINX
ln -sfn /etc/nginx/sites-available/weather99 /etc/nginx/sites-enabled/weather99
nginx -t
systemctl daemon-reload
systemctl enable weather99-web weather99-paper nginx
systemctl restart weather99-web weather99-paper
systemctl restart nginx
for attempt in {1..15}; do
    if curl --noproxy '*' -fsS --max-time 5 -o /dev/null \
        -H "Host: $PUBLIC_HOST" "http://127.0.0.1:${PUBLIC_PORT}/api/dashboard"; then
        systemctl is-active --quiet weather99-web weather99-paper nginx
        echo "Local HTTP check passed. From another machine check: http://${PUBLIC_HOST}:${PUBLIC_PORT}/"
        echo "Allow inbound TCP/${PUBLIC_PORT} in the cloud firewall and host firewall; see doc/deployment.md."
        exit 0
    fi
    sleep 2
done
echo "Local HTTP check failed. Run: journalctl -u weather99-web -n 80 --no-pager" >&2
exit 1
