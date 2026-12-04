# RDK Control Center — v0.3.0

A BlueOS-style companion computer for the **D-Robotics RDK X5**, in the role a Raspberry Pi plays on BlueOS. It runs a web dashboard for monitoring the board (CPU, BPU, temperatures, ROS2, cameras), and vehicle support: pick an autopilot board or the built-in ArduPilot SITL, a MAVLink server for Mission Planner/QGroundControl and your own apps, and a MAVLink Inspector.

## Using it

**Dashboard.** It listens only on the RDK's own loopback, so you open it through an SSH tunnel from your PC (keep this terminal open):

```bash
ssh -L 8088:127.0.0.1:8088 -L 8089:127.0.0.1:8089 sunrise@<RDK-IP>
```

Then browse to http://127.0.0.1:8088.

**LAN mode (like BlueOS).** Run `~/rdk-platform/scripts/enable_lan_dashboard.sh` once on the RDK. It sets a login password, backs up the config and Nginx file, opens port 8088 on the board's LAN addresses and restarts everything. After that, open `http://<RDK-IP>:8088` from any device on the network and log in. Run `--undo` to go back to tunnel-only, and do that before any upgrade, because the upgrade tool only accepts the loopback setup.

The backend, the dashboard and the Vehicle units all start at boot, so nothing needs starting by hand.

**`rdk.local` points to the wrong address.** If `eth0` keeps the factory static IP `192.168.127.10` while the board uses Wi‑Fi, avahi announces `rdk.local` on both, and other devices may pick the unreachable one. Limit avahi to the interface you use:

```bash
sudo cp -a /etc/avahi/avahi-daemon.conf /etc/avahi/avahi-daemon.conf.bak
sudo sed -i '/^\[server\]/a allow-interfaces=wlan0' /etc/avahi/avahi-daemon.conf
sudo systemctl restart avahi-daemon
```

Use `eth0` instead if the board is connected by cable with an address on your network. To undo, restore the `.bak` file and restart avahi.

**Ground station.** MAVLink is served straight on the network, as on BlueOS. You don't need the tunnel for it:

| Client | Connection |
|---|---|
| Mission Planner / QGroundControl | UDP `<RDK-IP>:14550` |
| pymavlink apps | `udpout:<RDK-IP>:14551` (or 14552/14553), or `tcp:<RDK-IP>:5777` |

Use this on your own network or hotspot only, because these ports accept MAVLink from anyone on the network.

## Docs

- [RDK install guide (v0.3.0)](docs/RDK_INSTALL_V0.3.0.md) covers setup on the board, enabling vehicle support, and the first flight
- [v0.3.0 architecture](docs/V0.3.0_ARCHITECTURE.md) (vehicle/MAVLink) and [core architecture](docs/ARCHITECTURE.md)
- [Hardware interfaces](docs/HARDWARE_INTERFACES.md), [security](docs/SECURITY.md), [deployment](docs/DEPLOYMENT.md), [upgrade recovery](docs/UPGRADE_RECOVERY.md)
- [ROS2 diagnostics](docs/ROS2_DIAGNOSTICS.md), [ROS2 logging](docs/ROS2_LOGGING_COMPATIBILITY.md)
- Camera: [IPC protocol](docs/CAMERA_IPC_PROTOCOL.md), [worker lifecycle](docs/CAMERA_WORKER_LIFECYCLE.md)
- [QA guide](docs/UNIFIED_QA_GUIDE.md), [changelog](CHANGELOG.md), [deployment record](docs/V0.3.0_DEPLOYMENT_RECORD.md) (private)

## Local development (on the PC, mock hardware)

Use `.venv-recovered` (Python 3.10). Don't run the target installer on the workstation.

```bash
cd backend
env -u PYTHONPATH -u PYTHONHOME RDK_CONFIG="$PWD/../config/mock.yaml" \
  ../.venv-recovered/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8089 --workers 1 --no-proxy-headers
```

In another terminal: `cd frontend && npm ci && npm run dev`, then open http://127.0.0.1:8088. Mock mode shows a banner.

`scripts/start.sh --mock` expects a `.venv`. To create one: `env -u PYTHONPATH -u PYTHONHOME python3.10 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt -r tests/requirements.txt`.

**Tests:** `./scripts/qa-full.sh` runs everything. For Python only: `.venv-recovered/bin/python -m pytest -q`.

Keep credentials, SSH keys and host-specific configs out of this folder and out of anything you publish.
