# Installing v0.3.0 (BlueOS-style vehicle support) on the RDK X5

This guide upgrades an RDK X5 that runs **v0.1.5** to **v0.3.0**. It uses the same reviewed, backed-up transaction as earlier releases, then turns the new vehicle features on in a separate, explicit step. Every step can be undone (§9).

Conventions:
- `RDK$` = a terminal **on the RDK** (logged in as `sunrise`)
- `PC$` = your workstation
- `<RDK-IP>` = the RDK's address on your network

Keep real addresses in your private notes, not in this file.

Time: about 30–45 min. Building mavlink-router takes most of it.

---

## 0. Before you start

1. **Cooling:** the fan must be running (project rule for physical work). Check the temperature is reasonable:
   ```bash
   RDK$ cat /sys/class/thermal/thermal_zone*/temp    # values are m°C; stay well below 73000
   ```
2. **Current version must be 0.1.5:**
   ```bash
   RDK$ curl -s http://127.0.0.1:8089/api/v1/health    # expect "version":"0.1.5","status":"ok"
   ```
3. **Internet on the RDK.** Step 2 needs apt and GitHub. The prepare step in §4 downloads Python wheels, including `pymavlink`.
4. **Free space:** at least 2 GB (`df -h /home`).

## 1. Check that the RDK can run ArduPilot SITL (2 min)

ArduPilot publishes no 64-bit ARM SITL. Like BlueOS on a Raspberry Pi 5, the RDK runs the 32-bit ARM build through the kernel's compatibility mode. Check this first:

```bash
RDK$ mkdir -p /tmp/sitl-check && cd /tmp/sitl-check
RDK$ curl -fLo arducopter https://firmware.ardupilot.org/Copter/stable/SITL_arm_linux_gnueabihf/arducopter
RDK$ chmod +x arducopter && file arducopter          # "ELF 32-bit LSB executable, ARM ... statically linked"
RDK$ timeout 8 ./arducopter --model X --home 35.879129,140.339683,7,0 -I0; echo "exit=$?"
```

| You see | Meaning |
|---|---|
| `bind port 5760 for SERIAL0` … then `exit=124` | ✅ Works. Continue. |
| `cannot execute binary file: Exec format error` | ❌ No 32-bit support. Finish the install, then use the fallback in §8. |

Clean up with `rm -rf /tmp/sitl-check`.

## 2. Build and install mavlink-router (15–25 min)

Ubuntu 22.04 has no package for it, so build it from source:

```bash
RDK$ sudo apt update
RDK$ sudo apt install -y git meson ninja-build pkg-config gcc g++
RDK$ cd ~ && git clone --recurse-submodules https://github.com/mavlink-router/mavlink-router
RDK$ cd mavlink-router && meson setup build . && ninja -C build
RDK$ sudo ninja -C build install
RDK$ command -v mavlink-routerd && mavlink-routerd --version   # usually /usr/bin/mavlink-routerd, "version v4…"
RDK$ systemctl is-enabled mavlink-router.service      # must be "disabled"
```

The install also adds a system `mavlink-router.service`. Leave it **disabled and stopped**: it would take the same ports. If it reports `enabled`, run `sudo systemctl disable --now mavlink-router.service`. This project uses its own user unit, `rdk-mavlink-router.service`.

If the build runs out of memory, use `ninja -C build -j2`.

## 3. Copy the release to the RDK

On the PC, the release archive and checksum are `release/rdk-control-center-0.3.0.tar.gz` and `release/rdk-control-center-0.3.0.tar.gz.sha256`.

```bash
PC$  scp release/rdk-control-center-0.3.0.tar.gz release/rdk-control-center-0.3.0.tar.gz.sha256 sunrise@<RDK-IP>:~/rdk-incoming/
RDK$ cd ~/rdk-incoming && sha256sum -c rdk-control-center-0.3.0.tar.gz.sha256      # must print OK
RDK$ mkdir ~/rdk-platform-0.3.0 && tar -xzf rdk-control-center-0.3.0.tar.gz -C ~/rdk-platform-0.3.0 --strip-components=1
RDK$ cat ~/rdk-platform-0.3.0/VERSION                   # 0.3.0
```

The staging folder `~/rdk-platform-0.3.0` must be new and must contain no `.venv`.

## 4. Prepare (nothing changes yet)

```bash
RDK$ /usr/bin/python3 ~/rdk-platform-0.3.0/scripts/upgrade.py prepare \
       --release ~/rdk-platform-0.3.0 --backup ~/rdk-backups/before-0.3.0
```

This backs up the full current install (source, venv, units, image). It also builds the new venv, including pymavlink, and builds the new dashboard image. It ends with `Prepared transaction: …/transaction.json`. Review it:

```bash
RDK$ /usr/bin/python3 ~/rdk-platform-0.3.0/scripts/upgrade.py status --transaction ~/rdk-backups/before-0.3.0
```

Stop here if the status shows anything other than `PREPARED`, or if prepare printed warnings you don't understand.

## 5. Apply (activates v0.3.0)

```bash
RDK$ /usr/bin/python3 ~/rdk-backups/before-0.3.0/recovery/upgrade.py apply \
       --transaction ~/rdk-backups/before-0.3.0/transaction.json
RDK$ curl -s http://127.0.0.1:8089/api/v1/health        # "version":"0.3.0","status":"ok"
```

As with v0.1.5, the upgrade **keeps your installed config and Nginx file**. Vehicle support is therefore still **off**: the Vehicle page says "disabled" and POST requests are refused. That is expected.

## 6. Turn on vehicle support (explicit step)

Back up the three files you are about to change:

```bash
RDK$ B=~/rdk-backups/before-0.3.0/vehicle-enable && mkdir -p $B
RDK$ cp -a ~/rdk-platform/config/rdkx5.yaml ~/rdk-platform/frontend/nginx.conf /etc/systemd/system/rdk-control-center.service $B/
```

**6a. Writable state folder and systemd unit.**

The hardened service makes `/home` read-only. v0.3.0 needs exactly one writable folder.

```bash
RDK$ mkdir -p ~/.local/state/rdk-platform && chmod 700 ~/.local/state/rdk-platform
RDK$ diff /etc/systemd/system/rdk-control-center.service ~/rdk-platform/services/rdk-control-center.service
```

The only difference should be the two new lines, `# v0.3.0: …` and `ReadWritePaths=-/home/sunrise/.local/state/rdk-platform`. If that's what you see:

```bash
RDK$ sudo install -m 0644 ~/rdk-platform/services/rdk-control-center.service /etc/systemd/system/
RDK$ sudo systemctl daemon-reload
```

**6b. Config.** In `~/rdk-platform/config/rdkx5.yaml` (JSON syntax), add the two lines below before the final `}`. Add a comma after the previous line.

```json
  "vehicle": {"enabled": true},
  "auth": {"enabled": false}
```

Check the file parses: `python3 -m json.tool ~/rdk-platform/config/rdkx5.yaml > /dev/null && echo OK`.

⚠️ Check `allowed_hosts` in the same file. If it lists anything besides `localhost` and `127.0.0.1` (a LAN address), the backend **refuses to start** with vehicle control but no login. In that case set `"auth": {"enabled": true}`, run `~/rdk-platform/.venv/bin/python ~/rdk-platform/scripts/set_password.py --config ~/rdk-platform/config/rdkx5.yaml`, and only then restart.

**6c. Nginx file.**

```bash
RDK$ diff $B/nginx.conf ~/rdk-platform-0.3.0/frontend/nginx.conf     # only the new vehicle/login lines
RDK$ cp ~/rdk-platform-0.3.0/frontend/nginx.conf ~/rdk-platform/frontend/nginx.conf
```

If your deployment uses the LAN file instead, the active Compose file mounts `frontend/nginx.lan.conf`; check with `grep nginx ~/rdk-platform/.deployment/*/compose.compat.json`. Back up and update `nginx.lan.conf` the same way, keeping your own addresses in its two `map`/`server_name` lines.

**6d. Vehicle units, and serial access for a real flight controller.**

```bash
RDK$ ~/rdk-platform/scripts/install_vehicle_units.sh --router "$(command -v mavlink-routerd)"
RDK$ loginctl show-user sunrise -p Linger          # Linger=yes (enabled for the camera in v0.1.5)
RDK$ sudo usermod -aG dialout sunrise              # only needed for a USB/UART flight controller
```

**v0.3.0 only, required on Ubuntu 22.04:** the shipped units use `%S`, which systemd 249 resolves to `~/.config` for user units. Point them at the real state folder (fixed in 0.3.1):

```bash
RDK$ sed -i 's|%S/rdk-platform|%h/.local/state/rdk-platform|g' ~/.config/systemd/user/rdk-sitl.service ~/.config/systemd/user/rdk-mavlink-router.service
RDK$ systemctl --user daemon-reload
```

**6e. Restart.**

```bash
RDK$ sudo systemctl restart rdk-control-center.service
RDK$ ~/rdk-platform/scripts/compose.sh up -d --force-recreate dashboard
RDK$ curl -s http://127.0.0.1:8089/api/v1/vehicle | python3 -m json.tool | head -5    # "enabled": true
```

## 7. First flight (mirrors BlueOS guide §3)

1. Open the dashboard through your usual SSH tunnel:
   ```bash
   PC$ ssh -N -L 8088:127.0.0.1:8088 sunrise@<RDK-IP>
   ```
   Then browse to http://127.0.0.1:8088 and open **Vehicle**.
2. **Change board** → **SITL** → **Set board**.
3. **Firmware update** → Vehicle type `copter`, Firmware `STABLE` → **Install firmware**. Wait for "Successfully installed new firmware". It downloads about 16 MB.
4. **SITL configuration**: frame `quad-x`, then **Drone Field Kawachi** → **Apply**.
5. **Start autopilot.** Within about 10 s the Vehicle panel shows *Heartbeat*, `QUADROTOR`, `STABILIZE`, and a position near 35.8791, 140.3397.
6. **Mission Planner** on a PC on the same network: connect with **UDPCl** to `<RDK-IP>` port `14550`. MAVLink does not go through the SSH tunnel; the RDK serves it directly on the network, like BlueOS. Then fly as in the course: **Actions** → `Guided` → **Set Mode** → **Arm** → right-click map → **Takeoff** `10`.
7. Open **MAVLink** to see the live message inspector.

Your pymavlink apps connect with `udpout:<RDK-IP>:14551` (or 14552/14553), or with `tcp:<RDK-IP>:5777`.

**Real flight controller instead of SITL:** plug it into the RDK by USB. Under **Change board**, choose the device (`/dev/serial/by-id/usb-…`) and baud `115200`, then **Set board** → **Start autopilot**.

**Security note:** with SITL running, ports 14550–14553, 5777 and 5760 accept MAVLink from anyone on the network, as on BlueOS. Use this on your own network or hotspot only. To expose the *dashboard* on the LAN instead of the tunnel, first enable login (`"auth": {"enabled": true}`, then `~/rdk-platform/.venv/bin/python ~/rdk-platform/scripts/set_password.py --config ~/rdk-platform/config/rdkx5.yaml`) and see `V0.3.0_ARCHITECTURE.md`.

## 8. Fallback: SITL without 32-bit support

Only needed if §1 failed. Install firmware once from the dashboard (step 7.3) so the parameter files exist. Then build a native arm64 SITL and put it in place:

```bash
RDK$ git clone --depth 1 --branch Copter-4.7.3 --recurse-submodules --shallow-submodules https://github.com/ArduPilot/ardupilot ~/ardupilot
RDK$ cd ~/ardupilot && Tools/environment_install/install-prereqs-ubuntu.sh -y && . ~/.profile
RDK$ ./waf configure --board sitl && ./waf copter                       # 30–60 min on the RDK
RDK$ install -m 0700 build/sitl/bin/arducopter ~/.local/state/rdk-platform/sitl/bin/ardupilot
```

Note: installing firmware from the dashboard again overwrites this binary.

## 8b. Optional: run headless like BlueOS

The RDK image boots to an XFCE desktop and runs `x11vnc` as root on port 5900. Nothing in this project needs either. To run headless (the packages stay installed):

```bash
RDK$ sudo systemctl disable --now x11vnc.service
RDK$ sudo systemctl set-default multi-user.target
RDK$ sudo systemctl stop lightdm.service
```

To undo: `sudo systemctl set-default graphical.target && sudo systemctl enable --now x11vnc.service && sudo systemctl start lightdm.service`.

## 9. Undo

- **Vehicle features only:**
  - press **Stop autopilot**
  - run `~/rdk-platform/scripts/install_vehicle_units.sh --uninstall`
  - copy the three files from `$B` back
  - run `sudo systemctl daemon-reload && sudo systemctl restart rdk-control-center.service`
- **Whole upgrade back to 0.1.5** (restores source, venv, units and image):
  ```bash
  RDK$ /usr/bin/python3 ~/rdk-backups/before-0.3.0/recovery/upgrade.py rollback \
         --transaction ~/rdk-backups/before-0.3.0/transaction.json
  ```
  Restore `/etc/systemd/system/rdk-control-center.service` from `$B` first if you changed it in 6a. The transaction refuses to overwrite a unit that changed since preparation.
- **mavlink-router:** `sudo ninja -C ~/mavlink-router/build uninstall`.

## Acceptance checklist (report back)

- [ ] §1 result (armhf works / fallback needed)
- [ ] `health` shows 0.3.0 ok; `vehicle.enabled` true
- [ ] SITL heartbeat at Kawachi on the Vehicle page
- [ ] Mission Planner connected over UDP 14550; Guided → arm → takeoff 10 m → land
- [ ] CPU and DDR temperatures during flight (Hardware page)
- [ ] Optional: USB flight controller detected under **Change board**
