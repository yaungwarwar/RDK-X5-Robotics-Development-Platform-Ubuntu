#!/usr/bin/env bash
# Install (or remove) the user-level vehicle and video units for the current user.
# Run on the target as the service user, never as root. Nothing is started or
# enabled: the backend starts the units, and restarts them after a reboot if the
# autopilot was running (BlueOS behaviour), so the units have no boot wiring.
#   scripts/install_vehicle_units.sh [--router /usr/bin/mavlink-routerd]
#   scripts/install_vehicle_units.sh --uninstall
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
router=/usr/bin/mavlink-routerd
uninstall=0
while (($#)); do
  case "$1" in
    --router) router="$2"; shift 2 ;;
    --uninstall) uninstall=1; shift ;;
    *) echo "Usage: $0 [--router PATH] | --uninstall" >&2; exit 2 ;;
  esac
done
[[ $EUID -ne 0 ]] || { echo "Run as the service user, not root." >&2; exit 1; }
units=(rdk-mavlink-router.service rdk-sitl.service rdk-video.service)
dest="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
if ((uninstall)); then
  systemctl --user stop "${units[@]}" 2>/dev/null || true
  for unit in "${units[@]}"; do rm -f -- "$dest/$unit"; done
  systemctl --user daemon-reload
  echo "Removed ${units[*]}. State in ~/.local/state/rdk-platform is kept."
  exit 0
fi
[[ "$router" == /* && -x "$router" ]] || { echo "mavlink-routerd not executable: $router" >&2; exit 1; }
[[ "$router" =~ ^/[A-Za-z0-9_./-]+$ ]] || { echo "Unsafe router path." >&2; exit 1; }
mkdir -p -- "$dest"
sed "s|@ROUTER_BINARY@|$router|" "$root/services/user/rdk-mavlink-router.service" > "$dest/rdk-mavlink-router.service"
install -m 0644 "$root/services/user/rdk-sitl.service" "$dest/rdk-sitl.service"
install -m 0644 "$root/services/user/rdk-video.service" "$dest/rdk-video.service"
systemctl --user daemon-reload
echo "Installed ${units[*]} into $dest (not started)."
