#!/usr/bin/env bash
# Push the workstation's backend, dashboard and Nginx files to the RDK and restart them.
# Run ON THE PC from anywhere:  scripts/push_to_rdk.sh [user@host]   (default: the `rdk` alias in ~/.ssh/config)
# Asks for the RDK password once (shared SSH connection) and sudo once (backend restart).
# On the RDK: backs up the files it replaces to ~/rdk-backups/push-<time>.tgz first.
# Restore: ssh <host> 'tar xzf ~/rdk-backups/push-<time>.tgz -C ~/rdk-platform' and re-run
#          ~/rdk-platform/scripts/enable_lan_dashboard.sh (or --undo for tunnel-only).
set -euo pipefail

HOST="${1:-${RDK_HOST:-rdk}}"
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
SOCK="$(mktemp -u /tmp/rdk-push-XXXXXX)"
SSH=(ssh -o ControlMaster=auto -o ControlPath="$SOCK" -o ControlPersist=120)
trap '"${SSH[@]}" -O exit "$HOST" 2>/dev/null || true' EXIT

FILES=(backend/app frontend/src frontend/nginx.conf frontend/nginx.lan.conf
       frontend/index.html frontend/package.json frontend/package-lock.json
       scripts/enable_lan_dashboard.sh scripts/video_stream.py scripts/install_vehicle_units.sh
       services/user/rdk-video.service)
cd "$ROOT"
for f in "${FILES[@]}"; do [ -e "$f" ] || { echo "missing $f" >&2; exit 1; }; done

echo "== Connecting to $HOST"
"${SSH[@]}" -o ConnectTimeout=10 "$HOST" true \
    || { echo "Cannot SSH to $HOST. Pass the address that works from this PC, e.g. $0 sunrise@<RDK-IP>" >&2; exit 1; }
"${SSH[@]}" "$HOST" 'test -d ~/rdk-platform/backend/app && test -f ~/rdk-platform/.deployment/active.json' \
    || { echo "~/rdk-platform is not an installed deployment on $HOST" >&2; exit 1; }

STAMP=$(date +%Y%m%d-%H%M%S)
echo "== Backing up the RDK's current files to ~/rdk-backups/push-$STAMP.tgz"
"${SSH[@]}" "$HOST" "mkdir -p ~/rdk-backups && cd ~/rdk-platform && tar czf ~/rdk-backups/push-$STAMP.tgz \$(ls -d ${FILES[*]} 2>/dev/null)"

echo "== Copying files"
tar czf - --exclude=__pycache__ --exclude='*.pyc' "${FILES[@]}" \
    | "${SSH[@]}" "$HOST" 'tar xzf - -C ~/rdk-platform'

echo "== Rebuilding the dashboard image and re-applying LAN mode (sudo may ask)"
"${SSH[@]}" -t "$HOST" 'set -e
cd ~/rdk-platform
read -r NGINX IMAGE < <(python3 - <<PY
import json
from pathlib import Path
root = Path.home() / "rdk-platform"
compose = root / json.loads((root / ".deployment/active.json").read_text())["compose"]
svc = json.loads(compose.read_text())["services"]["dashboard"]
print(svc["volumes"][0]["source"], svc["image"])
PY
)
# The active Nginx file gets the new loopback version; the LAN script re-opens it below.
[ "$NGINX" -ef frontend/nginx.conf ] || cp frontend/nginx.conf "$NGINX"
docker build -q -t "$IMAGE" frontend
# Video Streams user unit (the vehicle units are left as installed).
install -D -m 0644 services/user/rdk-video.service ~/.config/systemd/user/rdk-video.service
systemctl --user daemon-reload
if ls -d ~/rdk-backups/lan-* >/dev/null 2>&1; then
    scripts/enable_lan_dashboard.sh
else
    sudo systemctl restart rdk-control-center.service
    scripts/compose.sh up -d --force-recreate dashboard
fi
curl -fsS http://127.0.0.1:8089/api/v1/health >/dev/null && echo "Backend healthy"'
echo "Done. Reload the dashboard in your browser."
