# Changelog

## 0.3.1 — unreleased

- BlueOS-style look: blue gradient background, glass top bar with CPU/temperature/memory/disk
  and network widgets, sidebar vehicle banner, rounded cards. BlueOS menu names (Autopilot
  Firmware, MAVLink Inspector, System Information, Video Streams, Available Services, Version).
- **Autopilot Parameters**: load (with re-request of parameters lost over UDP), search, edit with
  PARAM_VALUE read-back, `.params` export and import with a change preview.
- **Vehicle Setup**: frame class/type, gyro/accelerometer (simple)/level/baro/compass calibration,
  autopilot reboot (all refused while armed), live STATUSTEXT/COMMAND_ACK messages.
- New guarded POST routes `parameters/{refresh,set}` and `vehicle/command/<kind>` (both Nginx files).
- `scripts/enable_lan_dashboard.sh` (LAN mode with login) and `scripts/push_to_rdk.sh` (deploy).
- **Video Streams**: left/right MIPI camera -> hardware scaler -> hardware H.264 (hobot_vio,
  zero-copy bind, bitrate control) -> ffmpeg stream copy -> RTP/UDP to up to 4 ground stations
  per stream (QGroundControl/Mission Planner UDP 5600). Worker `scripts/video_stream.py` in user
  unit `rdk-video.service`; config `video.json`, status `video-status.json`. Off until
  `"video": {"enabled": true}`. Streaming and the ROS2 camera unit refuse to run together.
  Verified on the X5: both cameras together at 30 fps; 640x480 at 1.5 Mbit/s target ~0.9 Mbit/s.
- Validation errors from custom validators now return 422 instead of a 500 (JSON-safe detail).
- QA mock backend keeps its state in the run's temporary folder.
- Vehicle user units name the state folder as `%h/.local/state/rdk-platform`.
  On systemd 249 (Ubuntu 22.04, the RDK X5) `%S` in user units is `~/.config`,
  so the v0.3.0 units could not find their files. Found during RDK acceptance
  on 2026-11-29; the installed units on the RDK were patched in place.

## 0.3.0 — BlueOS-style vehicle platform, Phases 0–2

- Vehicle page (BlueOS "Autopilot Firmware"): choose the board (SITL, discovered
  USB/UART flight controller, none), install ArduPilot SITL firmware
  (Copter/Plane/Rover × stable/beta/dev), set SITL frame and home (default Drone
  Field Kawachi), start/stop/restart the autopilot, and resume it after a reboot.
- MAVLink server through `mavlink-routerd` (user unit): UDP 14550 like BlueOS,
  app ports 14551–14553, TCP 5777, loopback endpoint for the dashboard.
- MAVLink Inspector page and a `vehicle` section in telemetry snapshots.
- Operator login (scrypt, HttpOnly SameSite=Strict session) and one shared write
  guard for every POST; camera control moved onto it. Vehicle control on a
  non-loopback host requires login.
- New runtime dependency: pymavlink 2.4.50 (+ lxml, fastcrc), hash-locked.
- See [docs/V0.3.0_ARCHITECTURE.md](docs/V0.3.0_ARCHITECTURE.md). Physical RDK
  acceptance pending. Install: reviewed `0.1.5 → 0.3.0` transaction plus an
  explicit enable step, see [docs/RDK_INSTALL_V0.3.0.md](docs/RDK_INSTALL_V0.3.0.md).

## 0.1.5 — camera power control

- Cameras tab: owner-enabled camera on/off (user-level `rdk-camera.service`),
  the only write path; disabled by default, same-origin + header guarded,
  refuses to start while a camera runs outside dashboard control.
- Camera laboratory: stacked 1088 × 2560 combined NV12 frames are decimated to
  the preview bounds instead of being rejected.

## 0.1.4 — maintenance (remediation)

- Dashboard WebSocket watchdog follows the advertised sampling interval
  (0.2–60 s) instead of a fixed 10 s; backend restarts mark a history gap.
- Upgrade transaction uses an explicit reviewed migration table (0.1.2 → 0.1.3
  only), rejects all other paths before any change, and runs every privileged
  command with `sudo -n` after a noninteractive probe.
- Camera laboratory: explicit `cleanup_failed` quarantine in `/lab/status`,
  explicit ACK protocol violations with close codes, and an IPC reader that
  stops even when Python 3.10 absorbs a cancellation.
- Deployed to the RDK as v0.1.4 on 2026-11-27 (dashboard and upgrade tooling).
- Proposed (not adopted): digest-pinned Dockerfile, multi-architecture hash
  lock, and `scripts/release_manifest.py` for manifests and provenance.

## 0.1.3 — development

- Disable external ROS library logs for the fixed graph probe, preserving the
  hardened service filesystem and Python exception diagnostics.
- Retain bounded stderr tail and upgrade from the active generated v0.1.2
  deployment to v0.1.3, with rollback to v0.1.2.
- Local regression and physical acceptance are recorded separately.

## 0.1.2 — release candidate

- Isolate application dependencies from vendor packages and retain the native ROS2 subprocess environment.
- Add private upgrade diagnostics, preparation state tracking, fresh retry, and direct 0.1.0 → 0.1.2 migration with rollback to 0.1.0.
- User-reported final workstation QA: 192 Python and 12 browser tests passed; physical target acceptance remains pending.

## 0.1.1 — 2026-11-24

Hardware compatibility and reliability maintenance release. Existing native/container boundaries, nine-page dark dashboard and read-only controls are preserved.

- **RDK-COMPAT-001:** remove the unconditional Compose CPU quota. An explicit read-only preflight resolves the local Docker cgroup version/driver and parent hierarchy, verifies effective controllers and interfaces, preserves memory/PID limits, and generates a separate, validated compatibility configuration. Missing required isolation fails closed. Upgrade preserves the operational administrator quota workaround.
- Read native X5 BPU `ratio` as an integer 0–100 percentage, preserving zero. Add an Overview/BPU utilization gauge and bounded history. Dynamic physical inference-load validation remains pending.
- Discover hwmon by `name=pvt` and read dedicated `temp2_input` in a single isolated child. Timeout, bounded retries/backoff and quarantine prevent slow/uninterruptible reads from blocking hardware sampling or accumulating children. Expose an optional, separately named CPU-temperature proxy from the existing `thermal-cpu` measurement; never substitute it into BPU temperature.
- **RDK-COMPAT-002:** default ROS2 timeout becomes eight seconds (validated 2–30). Distinguish environment, timeout, process-exit, JSON, schema and output-limit errors. Record duration, last success, consecutive failures and sanitized bounded stderr. Preserve the last successful graph with original timestamps and explicit stale status during failures. No overlapping probes.
- Discover combined-image calibration topics; a missing JPEG publisher is independent of other camera availability.
- Correct aggregate CPU usage when an individual core has zero elapsed jiffies; preserve actual reset/warmup/missing samples. Render isolated valid chart points and insert visible gaps for missed telemetry sequences without interpolation.
- Add explicit prepare/apply/rollback upgrade transactions, source/venv/unit/drop-in/image backups, staged validation/build, local health checks and a recovery script retained outside the active installation.
- Retain devfreq precision to one Hz in MHz representation, without the vendor utility's 100 MHz upward rounding. Never run hrut_somstatus or touch its profiler controls.
- Preserve the 79-test Python baseline and six browser baseline tests; update only assertions required by eight-second probes, bounded subprocess injection and the verified graph fixture. Add maintenance regression coverage and updated documentation/screenshots.

## 0.1.0

Initial read-only native monitoring backend, mock fixtures, responsive nine-page frontend, Nginx/Compose configuration, systemd template and local tests. The user subsequently reported successful physical X5 deployment and provided the compatibility evidence addressed above.
