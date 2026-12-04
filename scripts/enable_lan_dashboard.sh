#!/usr/bin/env bash
# Open the dashboard on the LAN, BlueOS-style: http://<RDK-IP>:8088 with an operator login.
# Run ON THE RDK as the service user (sunrise), from anywhere:
#   ~/rdk-platform/scripts/enable_lan_dashboard.sh            # auto-detect addresses
#   ~/rdk-platform/scripts/enable_lan_dashboard.sh 192.168.1.20 rdk.local
#   ~/rdk-platform/scripts/enable_lan_dashboard.sh --undo     # back to loopback + SSH tunnel
#   ~/rdk-platform/scripts/enable_lan_dashboard.sh --new-password
# Backups go to ~/rdk-backups/lan-<time>/. The upgrade tool only accepts a loopback
# Nginx file, so run --undo before any future upgrade.
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG="$ROOT/config/rdkx5.yaml"
VENV_PY="$ROOT/.venv/bin/python"
STATE="$HOME/.local/state/rdk-platform"
BACKUPS="$HOME/rdk-backups"
UNIT=rdk-control-center.service

die() { echo "ERROR: $*" >&2; exit 1; }
[ "$(id -u)" -ne 0 ] || die "run as the service user (sunrise), not root/sudo"
[ -f "$CONFIG" ] || die "missing $CONFIG"
[ -x "$VENV_PY" ] || die "missing $VENV_PY"

# The Nginx file the running dashboard actually mounts (from the active compose file).
NGINX=$(python3 - "$ROOT" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
compose = root / json.loads((root / ".deployment/active.json").read_text())["compose"]
print(json.loads(compose.read_text())["services"]["dashboard"]["volumes"][0]["source"])
PY
) || die "cannot read the active deployment (.deployment/active.json)"
[ -f "$NGINX" ] || die "active Nginx file $NGINX not found"

restart() {
    echo "== Restarting backend (sudo may ask for your password) and dashboard"
    sudo systemctl restart "$UNIT"
    "$ROOT/scripts/compose.sh" up -d --force-recreate dashboard
    for _ in $(seq 1 20); do
        curl -fsS -o /dev/null http://127.0.0.1:8089/api/v1/health 2>/dev/null && return 0
        sleep 1
    done
    die "backend did not come back; check: journalctl -u $UNIT -n 50"
}

if [ "${1:-}" = "--undo" ]; then
    last=$(ls -1d "$BACKUPS"/lan-* 2>/dev/null | head -1) || true  # oldest = original loopback setup
    [ -n "$last" ] || die "no backup in $BACKUPS/lan-*"
    echo "== Restoring config and Nginx file from $last"
    cp -a "$last/rdkx5.yaml" "$CONFIG"
    cp "$last/nginx.conf" "$NGINX"
    restart
    echo "Done. Dashboard is loopback-only again; use the SSH tunnel."
    exit 0
fi

NEW_PASSWORD=0
if [ "${1:-}" = "--new-password" ]; then NEW_PASSWORD=1; shift; fi

# Addresses browsers will use: given ones, or this board's IPv4s (not Docker) plus <hostname>.local.
if [ $# -gt 0 ]; then
    ADDRS=("$@")
else
    mapfile -t ADDRS < <(hostname -I | tr ' ' '\n' | grep -E '^[0-9]+(\.[0-9]+){3}$' | grep -vE '^172\.(1[7-9]|2[0-9]|3[01])\.')
    if systemctl is-active --quiet avahi-daemon 2>/dev/null; then ADDRS+=("$(hostname).local"); fi
fi
[ ${#ADDRS[@]} -gt 0 ] || die "no LAN address found; pass one, e.g. $0 192.168.1.20"
echo "== Dashboard will be reachable at:"; printf '   http://%s:8088\n' "${ADDRS[@]}"

B="$BACKUPS/lan-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$B"
cp -a "$CONFIG" "$B/rdkx5.yaml"
cp -a "$NGINX" "$B/nginx.conf"
echo "== Backup: $B"

# 1. Operator password (must exist before login is switched on).
if [ "$NEW_PASSWORD" = 1 ] || [ ! -f "$STATE/auth.json" ]; then
    echo "== Choose the dashboard login password (this is what you type in the browser)"
    "$VENV_PY" "$ROOT/scripts/set_password.py" --config "$CONFIG"
else
    echo "== Keeping the existing login password (use --new-password to change it)"
fi

# 2. Backend config: LAN hosts/origins and login on.
python3 - "$CONFIG" "${ADDRS[@]}" <<'PY'
import json, sys
path, addrs = sys.argv[1], sys.argv[2:]
cfg = json.load(open(path))
hosts = ["localhost", "127.0.0.1"] + addrs
cfg["allowed_hosts"] = list(dict.fromkeys(hosts))
cfg["allowed_origins"] = list(dict.fromkeys(f"http://{h}:8088" for h in hosts))
cfg.setdefault("auth", {})["enabled"] = True
tmp = path + ".tmp"
with open(tmp, "w") as f:
    json.dump(cfg, f, indent=2); f.write("\n")
import os; os.replace(tmp, path)
PY
env -u PYTHONPATH -u PYTHONHOME "$VENV_PY" -c "import sys; sys.path.insert(0, '$ROOT/backend'); from app.config.settings import load_settings; load_settings('$CONFIG')" \
    || { cp -a "$B/rdkx5.yaml" "$CONFIG"; die "new config rejected; restored the backup"; }

# 3. Nginx: listen on all interfaces, accept the LAN names and origins.
python3 - "$NGINX" "${ADDRS[@]}" <<'PY'
import re, sys
path, addrs = sys.argv[1], sys.argv[2:]
text = open(path).read()
text = re.sub(r"listen\s+[0-9.]+:8088", "listen 0.0.0.0:8088", text)
text = re.sub(r"server_name [^;]*;", "server_name " + " ".join(["localhost", "127.0.0.1", *addrs]) + ";", text)
text = re.sub(r'\n\s*"http://(?!localhost:|127\.0\.0\.1:)[^"]+:8088" 1;', "", text)
anchor = '        "http://localhost:8088" 1;'
assert anchor in text, "origin map anchor not found"
text = text.replace(anchor, "".join(f'        "http://{a}:8088" 1;\n' for a in addrs) + anchor)
open(path, "w").write(text)
PY
# The dashboard image ENTRYPOINT is nginx, so pass only its arguments.
IMAGE=$(docker inspect --format '{{.Config.Image}}' "$(docker ps -q --filter name=dashboard | head -1)" 2>/dev/null || echo rdk-control-center-dashboard:0.3.0)
docker run --rm --read-only --tmpfs /tmp -v "$NGINX:/etc/nginx/nginx.conf:ro" "$IMAGE" -t -q \
    || { cp "$B/nginx.conf" "$NGINX"; cp -a "$B/rdkx5.yaml" "$CONFIG"; die "Nginx test failed; restored the backups"; }

# 4. Firewall, if one is on.
if command -v ufw >/dev/null && sudo ufw status 2>/dev/null | grep -q '^Status: active'; then
    echo "== ufw is active: allowing TCP 8088"
    sudo ufw allow 8088/tcp
fi

restart

echo "== Check"
for a in "${ADDRS[@]}"; do
    code=$(curl -s -o /dev/null -w '%{http_code}' "http://$a:8088/" || true)
    echo "   http://$a:8088/ -> $code"
done
echo "Done. Open http://${ADDRS[0]}:8088 from any device on this network and log in."
echo "To go back to tunnel-only: $0 --undo"
