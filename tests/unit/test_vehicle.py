"""v0.3.0 Phase 0-2: auth, BlueOS-style vehicle manager, router config, SITL installer."""

import io
import json
import socket
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.adapters import auth as auth_mod
from app.adapters.mavlink_client import MavlinkClient, MessageStats, clean_fields, summarize
from app.adapters.sitl import (
    FRAMES,
    SitlError,
    SitlInstaller,
    check_elf,
    fetch,
    launch_environment,
    parse_git_version,
)
from app.adapters.state import StateDir
from app.adapters.vehicle import (
    Board,
    SitlChoice,
    VehicleError,
    VehicleManager,
    discover_serial,
    render_router_conf,
)
from app.config.settings import Settings, VehicleSettings
from app.main import create_app

ORIGIN = "http://localhost:8088"
VEHICLE = {"origin": ORIGIN, "x-rdk-request": "vehicle-control"}
AUTH = {"origin": ORIGIN, "x-rdk-request": "auth"}
GIT_VERSION = (
    "commit d9c5097c3d8333435712ffed86bca8ce00c4bb46\nAuthor: x\n\nAPMVERSION: ArduCopter V4.7.3\n"
)


# ----- settings -------------------------------------------------------------
def test_vehicle_on_lan_requires_auth():
    with pytest.raises(ValidationError, match="requires auth.enabled"):
        Settings(allowed_hosts=["192.168.42.1"], vehicle={"enabled": True})
    Settings(allowed_hosts=["192.168.42.1"], vehicle={"enabled": True}, auth={"enabled": True})
    Settings(allowed_hosts=["localhost"], vehicle={"enabled": True})


@pytest.mark.parametrize(
    "vehicle",
    [
        {"gcs_udp_port": 14560},  # collides with backend port
        {"tcp_port": 5760},  # collides with SITL
        {"uart_devices": ["/dev/../etc/passwd"]},
        {"uart_devices": ["/dev/ttyS1; reboot"]},
        {"router_binary": "mavlink-routerd"},
        {"gcs_bind": "192.168.1.5"},
        {"sitl_home": {"lat": 95.0}},
        {"unknown": 1},
    ],
)
def test_vehicle_settings_rejected(vehicle):
    with pytest.raises(ValidationError):
        Settings(vehicle=vehicle)


def test_state_dir_default_matches_systemd_state_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert Settings().resolved_state_dir() == tmp_path / "rdk-platform"
    assert Settings(state_dir="/srv/rdk").resolved_state_dir().as_posix() == "/srv/rdk"
    with pytest.raises(ValidationError):
        Settings(state_dir="relative/path")


# ----- auth -----------------------------------------------------------------
def test_password_hash_roundtrip_and_rejections():
    record = auth_mod.hash_password("correct horse")
    assert record["scheme"] == "scrypt" and "correct horse" not in json.dumps(record)
    assert auth_mod.verify_password("correct horse", record)
    assert not auth_mod.verify_password("wrong horse!", record)
    assert not auth_mod.verify_password("correct horse", record | {"n": 2})  # weakened params
    with pytest.raises(ValueError):
        auth_mod.hash_password("short")


def make_auth(tmp_path, clock):
    state = StateDir(tmp_path)
    state.write_json(auth_mod.PASSWORD_FILE, auth_mod.hash_password("operator-pass"))
    return auth_mod.Auth(True, state, session_hours=1.0, clock=clock)


def test_login_lockout_and_session_expiry(tmp_path):
    now = [0.0]
    a = make_auth(tmp_path, lambda: now[0])
    for _ in range(auth_mod.MAX_FAILURES):
        with pytest.raises(auth_mod.AuthError):
            a.login("nope-nope")
    with pytest.raises(auth_mod.AuthError) as locked:
        a.login("operator-pass")
    assert locked.value.status == 429
    now[0] += auth_mod.LOCKOUT_SECONDS + 1
    token = a.login("operator-pass")
    assert a.valid(token) and not a.valid("forged")
    now[0] += 3601
    assert not a.valid(token)


def test_password_file_is_owner_only(tmp_path):
    path = StateDir(tmp_path).write_json("auth.json", {"x": 1})
    assert oct(path.stat().st_mode & 0o777) == "0o600"


@pytest.fixture
def auth_client(tmp_path):
    settings = Settings(
        mode="mock",
        allowed_hosts=["testserver"],
        auth={"enabled": True},
        vehicle={"enabled": True},
        camera_control_enabled=True,
        state_dir=str(tmp_path),
    )
    StateDir(tmp_path).write_json(auth_mod.PASSWORD_FILE, auth_mod.hash_password("operator-pass"))
    with TestClient(create_app(settings)) as client:
        yield client


def test_writes_require_login_when_auth_enabled(auth_client):
    c = auth_client
    assert c.get("/api/v1/auth/status").json() == {
        "enabled": True,
        "configured": True,
        "authenticated": False,
    }
    assert c.post("/api/v1/vehicle/autopilot/stop", headers=VEHICLE).status_code == 401
    assert (
        c.post(
            "/api/v1/camera/control/start",
            headers={"origin": ORIGIN, "x-rdk-request": "camera-control"},
        ).status_code
        == 401
    )
    assert (
        c.post("/api/v1/auth/login", headers=AUTH, json={"password": "bad-password"}).status_code
        == 401
    )
    assert c.post("/api/v1/auth/login", json={"password": "operator-pass"}).status_code == 403
    ok = c.post("/api/v1/auth/login", headers=AUTH, json={"password": "operator-pass"})
    assert ok.status_code == 200 and ok.json()["authenticated"] is True
    cookie = ok.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
    assert c.post("/api/v1/vehicle/autopilot/stop", headers=VEHICLE).status_code == 200
    assert c.post("/api/v1/auth/logout", headers=AUTH).json()["authenticated"] is False
    assert c.post("/api/v1/vehicle/autopilot/stop", headers=VEHICLE).status_code == 401


def test_login_without_password_file_is_explicit(tmp_path):
    settings = Settings(
        mode="mock", allowed_hosts=["testserver"], auth={"enabled": True}, state_dir=str(tmp_path)
    )
    with TestClient(create_app(settings)) as c:
        assert c.get("/api/v1/auth/status").json()["configured"] is False
        r = c.post("/api/v1/auth/login", headers=AUTH, json={"password": "anything1"})
        assert r.status_code == 503 and "set_password" in r.json()["detail"]


# ----- router config and discovery -----------------------------------------
def test_router_conf_sitl_and_serial():
    v = VehicleSettings(enabled=True)
    sitl = render_router_conf(v, Board(kind="sitl"))
    assert "[TcpEndpoint autopilot]\nAddress=127.0.0.1\nPort=5760" in sitl
    assert "[UdpEndpoint gcs]\nMode=Server\nAddress=0.0.0.0\nPort=14550" in sitl
    assert "[UdpEndpoint dashboard]\nMode=Normal\nAddress=127.0.0.1\nPort=14560" in sitl
    assert sitl.count("[UdpEndpoint app") == 3 and "TcpServerPort=5777" in sitl
    serial = render_router_conf(v, Board(kind="serial", device="/dev/ttyACM0", baud=921600))
    assert "[UartEndpoint autopilot]\nDevice=/dev/ttyACM0\nBaud=921600" in serial
    assert "autopilot" not in render_router_conf(v, Board(kind="none"))


def test_serial_discovery_dedupes_by_real_path(tmp_path, monkeypatch):
    tables = {
        "/dev/serial/by-id/*": ["/dev/serial/by-id/usb-CUAV_X7-if00"],
        "/dev/ttyACM*": ["/dev/ttyACM0"],
        "/dev/ttyUSB*": [],
    }
    monkeypatch.setattr(
        "os.path.realpath",
        lambda p: "/dev/ttyACM0" if "CUAV" in p or p == "/dev/ttyACM0" else p,
    )
    found = discover_serial(["/dev/ttyS1"], lambda pattern: tables[pattern], exists=lambda p: True)
    assert [f["path"] for f in found] == ["/dev/serial/by-id/usb-CUAV_X7-if00", "/dev/ttyS1"]
    assert found[1]["interface"] == "uart" and found[0]["interface"] == "usb"


# ----- vehicle manager with fake systemd -----------------------------------
class FakeUnits:
    def __init__(self):
        self.state = {"rdk-mavlink-router.service": "inactive", "rdk-sitl.service": "inactive"}
        self.calls = []

    def __call__(self, argv, **kwargs):
        assert argv[:2] == ["/usr/bin/systemctl", "--user"] and "shell" not in kwargs
        self.calls.append(argv[2:])
        if argv[2] == "show":
            s = self.state[argv[3]]
            return SimpleNamespace(
                returncode=0,
                stdout=f"LoadState=loaded\nActiveState={s}\nSubState=x\nMainPID=0\n",
                stderr="",
            )
        action, unit = argv[-2], argv[-1]
        self.state[unit] = "inactive" if action == "stop" else "active"
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def actions(self):
        return [c for c in self.calls if c[0] == "--no-block"]


@pytest.fixture
def manager(tmp_path):
    settings = Settings(vehicle={"enabled": True}, state_dir=str(tmp_path))
    state = StateDir(tmp_path)
    units = FakeUnits()
    installer = SitlInstaller(state, opener=None, machine="x86_64")
    m = VehicleManager(settings, state, installer, globber=lambda p: [], runner=units)
    return m, units, state


def fake_firmware(state):
    state.write_json(
        "sitl/firmware.json", {"vehicle": "copter", "channel": "stable", "version": "V4.7.3"}
    )


def test_autopilot_requires_board_and_firmware(manager):
    m, units, state = manager
    with pytest.raises(VehicleError, match="Choose a board"):
        m.autopilot("start")
    m.set_board(Board(kind="sitl"))
    with pytest.raises(VehicleError, match="Install SITL firmware"):
        m.autopilot("start")
    assert units.actions() == []


def test_sitl_start_writes_env_and_starts_sitl_then_router(manager):
    m, units, state = manager
    m.set_board(Board(kind="sitl"))
    fake_firmware(state)
    status = m.autopilot("start")
    assert units.actions() == [
        ["--no-block", "start", "rdk-sitl.service"],
        ["--no-block", "start", "rdk-mavlink-router.service"],
    ]
    env = state.path("sitl.env").read_text()
    assert "SITL_MODEL=X\n" in env and "SITL_HOME=35.879129,140.339683,7,0\n" in env
    assert "copter.parm" in env and "copter-X.parm" in env and "SITL_BASE_PORT=5760" in env
    assert "Port=5760" in state.path("mavlink-router.conf").read_text()
    assert status["router"]["state"] == "active" and m.load().autostart is True
    m.autopilot("stop")
    assert units.state == {"rdk-mavlink-router.service": "inactive", "rdk-sitl.service": "inactive"}
    assert m.load().autostart is False


def test_resume_after_reboot_only_when_it_was_running(manager):
    m, units, state = manager
    assert m.resume() is None and units.actions() == []
    m.set_board(Board(kind="sitl"))
    fake_firmware(state)
    m.autopilot("start")
    units.state = dict.fromkeys(units.state, "inactive")  # reboot
    m.resume()
    assert units.state["rdk-mavlink-router.service"] == "active"


def test_serial_board_must_be_discovered(manager):
    m, units, state = manager
    with pytest.raises(VehicleError, match="not among the discovered"):
        m.set_board(Board(kind="serial", device="/dev/sda", baud=115200))
    m.globber = lambda p: ["/dev/ttyACM0"] if p == "/dev/ttyACM*" else []
    with pytest.raises(VehicleError, match="baud"):
        m.set_board(Board(kind="serial", device="/dev/ttyACM0", baud=1234))
    m.set_board(Board(kind="serial", device="/dev/ttyACM0", baud=115200))
    m.autopilot("start")
    assert units.actions() == [["--no-block", "start", "rdk-mavlink-router.service"]]
    assert "Device=/dev/ttyACM0" in state.path("mavlink-router.conf").read_text()


def test_frame_change_wipes_eeprom_and_restarts_running_sitl(manager):
    m, units, state = manager
    m.set_board(Board(kind="sitl"))
    fake_firmware(state)
    m.autopilot("start")
    eeprom = state.ensure("sitl/run") / "eeprom.bin"
    eeprom.write_bytes(b"params")
    result = m.set_sitl(SitlChoice(frame="quad-x", home=[35.0, 139.0, 10.0, 90.0]))
    assert eeprom.exists() and result["restarted"] is True  # home only: params kept
    m.set_sitl(SitlChoice(frame="hexa-x"))
    assert not eeprom.exists()
    with pytest.raises(VehicleError, match="Frame does not match"):
        m.set_sitl(SitlChoice(vehicle="plane", frame="quad-x"))
    with pytest.raises(VehicleError, match="out of range"):
        m.set_sitl(SitlChoice(home=[95.0, 0.0, 0.0, 0.0]))


def test_firmware_install_refused_while_running(manager):
    m, units, state = manager
    m.set_board(Board(kind="sitl"))
    fake_firmware(state)
    m.autopilot("start")
    with pytest.raises(VehicleError, match="Stop the autopilot"):
        m.install_firmware("copter", "beta")


def test_disabled_vehicle_runs_nothing(tmp_path):
    units = FakeUnits()
    m = VehicleManager(
        Settings(state_dir=str(tmp_path)),
        StateDir(tmp_path),
        SitlInstaller(StateDir(tmp_path)),
        runner=units,
    )
    with pytest.raises(VehicleError) as error:
        m.autopilot("start")
    assert error.value.status == 403 and units.calls == []


# ----- SITL installer ------------------------------------------------------
class FakeHTTP:
    def __init__(self, files):
        self.files, self.urls = files, []

    def __call__(self, request, timeout):
        url = request.full_url
        self.urls.append(url)
        if url not in self.files:
            raise OSError("404")
        body = self.files[url]
        response = io.BytesIO(body)
        response.status = 200
        response.__enter__ = lambda: response  # type: ignore[method-assign]
        return _Ctx(response)


class _Ctx:
    def __init__(self, r):
        self.r = r

    def __enter__(self):
        return self.r

    def __exit__(self, *a):
        return False


def elf(machine):
    return b"\x7fELF\x02\x01\x01" + b"\0" * 11 + machine.to_bytes(2, "little") + b"\0" * 100


def firmware_files(machine=62, platform_dir="SITL_x86_64_linux_gnu"):
    base = f"https://firmware.ardupilot.org/Copter/stable/{platform_dir}"
    commit = "d9c5097c3d8333435712ffed86bca8ce00c4bb46"
    files = {f"{base}/git-version.txt": GIT_VERSION.encode(), f"{base}/arducopter": elf(machine)}
    for _, params in FRAMES["copter"].values():
        for rel in params:
            files[
                f"https://raw.githubusercontent.com/ArduPilot/ardupilot/{commit}/Tools/autotest/{rel}"
            ] = b"FRAME_CLASS 1\n"
    return files


def test_installer_downloads_pinned_params_and_records_sha(tmp_path):
    state = StateDir(tmp_path)
    http = FakeHTTP(firmware_files())
    record = SitlInstaller(state, opener=http, machine="x86_64").install("copter", "stable")
    assert record["version"] == "ArduCopter V4.7.3" and len(record["sha256"]) == 64
    assert (tmp_path / "sitl/bin/ardupilot").stat().st_mode & 0o777 == 0o700
    assert sorted(p.name for p in (tmp_path / "sitl/params").iterdir()) == [
        "copter-X.parm",
        "copter-hexa.parm",
        "copter-octa.parm",
        "copter.parm",
    ]
    assert all(u.startswith("https://") for u in http.urls)
    assert json.loads((tmp_path / "sitl/firmware.json").read_text())["commit"].startswith("d9c5")


def test_installer_uses_armhf_build_on_aarch64_and_checks_arch(tmp_path):
    state = StateDir(tmp_path)
    good = FakeHTTP(firmware_files(machine=40, platform_dir="SITL_arm_linux_gnueabihf"))
    assert (
        SitlInstaller(state, opener=good, machine="aarch64").install("copter", "stable")["platform"]
        == "SITL_arm_linux_gnueabihf"
    )
    wrong = FakeHTTP(firmware_files(machine=62, platform_dir="SITL_arm_linux_gnueabihf"))
    with pytest.raises(SitlError, match="different CPU"):
        SitlInstaller(StateDir(tmp_path / "b"), opener=wrong, machine="aarch64").install(
            "copter", "stable"
        )
    assert not (tmp_path / "b/sitl/firmware.json").exists()


def test_background_install_reports_failure(tmp_path):
    inst = SitlInstaller(StateDir(tmp_path), opener=FakeHTTP({}), machine="x86_64")
    inst.start("copter", "stable")
    inst.thread.join(5)
    assert inst.progress["state"] == "failed" and "download failed" in inst.progress["message"]


def test_fetch_rules(tmp_path):
    with pytest.raises(SitlError, match="HTTPS"):
        fetch("http://firmware.ardupilot.org/x", None, 10)
    big = FakeHTTP({"https://h/x": b"a" * 100})
    with pytest.raises(SitlError, match="size limit"):
        fetch("https://h/x", None, 10, big)
    with pytest.raises(SitlError):
        parse_git_version("no commit here")
    bad = tmp_path / "bad"
    bad.write_bytes(b"#!/bin/sh\n" + b"x" * 30)
    with pytest.raises(SitlError, match="not an ELF"):
        check_elf(bad, 62)


def test_launch_environment_matches_vehicleinfo(tmp_path):
    env = launch_environment("copter", "hexa-x", [35.879129, 140.339683, 7.0, 0.0], 5760, tmp_path)
    assert env["SITL_MODEL"] == "hexax"
    assert env["SITL_DEFAULTS"].split(",") == [
        str(tmp_path / "sitl/params" / n)
        for n in ("copter.parm", "copter-hexa.parm", "copter-X.parm")
    ]


# ----- MAVLink stats -------------------------------------------------------
def test_stats_summary_rates_and_bounds():
    now = [100.0]
    stats = MessageStats(clock=lambda: now[0])
    for _ in range(5):
        stats.record(
            "HEARTBEAT",
            1,
            1,
            {"type": 2, "autopilot": 3, "base_mode": 217, "custom_mode": 4, "system_status": 4},
            3,
        )
        stats.record("HEARTBEAT", 255, 190, {"type": 6, "autopilot": 8}, 8)  # Mission Planner
        now[0] += 1.0
    summary = summarize(stats, 5.0, None, lambda hb: "GUIDED", clock=lambda: now[0])
    assert summary["connected"]["value"] is True and summary["system_id"]["value"] == 1
    assert summary["armed"]["value"] is True and summary["mode"]["value"] == "GUIDED"
    assert summary["latitude"]["value"] is None and summary["latitude"]["status"] == "unavailable"
    rows = {(r["system_id"], r["name"]): r for r in stats.inspector()["messages"]}
    assert rows[(1, "HEARTBEAT")]["rate_hz"] == pytest.approx(1.0)
    now[0] += 30
    assert stats.inspector()["messages"][0]["rate_hz"] == 0.0  # silent stream decays
    assert summarize(stats, 5.0, clock=lambda: now[0])["connected"]["value"] is False
    for i in range(400):
        stats.record(f"T{i}", 1, 1, {})
    assert sum(1 for k in stats.messages if k[:2] == (1, 1)) == 256


def test_clean_fields_is_json_safe():
    out = clean_fields(
        {
            "mavpackettype": "X",
            "a": float("nan"),
            "b": b"\x01",
            "c": "ab\x00\x00",
            "d": [float("inf"), 1],
        }
    )
    assert out == {"a": None, "b": "01", "c": "ab", "d": [None, 1]}
    json.dumps(out, allow_nan=False)


def test_real_udp_heartbeat_reaches_client():
    from pymavlink.dialects.v20 import ardupilotmega as mav

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    client = MavlinkClient(port, stale_after=5.0)
    client.start()
    try:
        sender = mav.MAVLink(None, srcSystem=1, srcComponent=1)
        packet = sender.heartbeat_encode(2, 3, 217, 4, 4).pack(sender)
        out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        deadline = time.time() + 5
        while time.time() < deadline and client.summary()["connected"]["value"] is not True:
            out.sendto(packet, ("127.0.0.1", port))
            time.sleep(0.1)
        summary = client.summary()
        assert summary["connected"]["value"] is True
        assert (
            summary["mode"]["value"] == "GUIDED"
            and summary["vehicle_type"]["value"] == "MAV_TYPE_QUADROTOR"
        )
    finally:
        client.stop()


# ----- API in mock mode ----------------------------------------------------
@pytest.fixture
def client(tmp_path):
    settings = Settings(
        mode="mock",
        allowed_hosts=["testserver"],
        vehicle={"enabled": True},
        state_dir=str(tmp_path),
    )
    with TestClient(create_app(settings)) as c:
        yield c


def test_mock_blueos_flow(client):
    assert client.get("/api/v1/vehicle").json()["telemetry"]["connected"]["value"] is False
    assert client.post("/api/v1/vehicle/autopilot/start", headers=VEHICLE).status_code == 409
    assert (
        client.post("/api/v1/vehicle/board", headers=VEHICLE, json={"kind": "sitl"}).status_code
        == 200
    )
    r = client.post(
        "/api/v1/vehicle/firmware", headers=VEHICLE, json={"vehicle": "copter", "channel": "dev"}
    )
    assert r.json()["sitl"]["firmware"]["channel"] == "dev"
    started = client.post("/api/v1/vehicle/autopilot/start", headers=VEHICLE).json()
    assert started["router"]["state"] == "active" and started["sitl_service"]["state"] == "active"
    status = client.get("/api/v1/vehicle").json()
    assert status["telemetry"]["connected"]["value"] is True
    assert status["telemetry"]["latitude"]["value"] == pytest.approx(35.879129)
    names = {m["name"] for m in client.get("/api/v1/mavlink/messages").json()["messages"]}
    assert {"HEARTBEAT", "GLOBAL_POSITION_INT"} <= names
    assert "vehicle" in client.get("/api/v1/snapshot").json()["data"]


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"origin": ORIGIN},
        {"x-rdk-request": "vehicle-control"},
        {"origin": "http://evil.example", "x-rdk-request": "vehicle-control"},
        {"origin": ORIGIN, "x-rdk-request": "camera-control"},
    ],
)
def test_vehicle_writes_require_origin_and_header(client, headers):
    assert (
        client.post("/api/v1/vehicle/board", headers=headers, json={"kind": "sitl"}).status_code
        == 403
    )
    assert client.get("/api/v1/vehicle").json()["board"]["kind"] == "none"


def test_vehicle_body_validation(client):
    assert (
        client.post(
            "/api/v1/vehicle/board", headers=VEHICLE, json={"kind": "sitl", "x": 1}
        ).status_code
        == 422
    )
    assert (
        client.post("/api/v1/vehicle/board", headers=VEHICLE, json={"kind": "rm -rf"}).status_code
        == 422
    )
    assert (
        client.post("/api/v1/vehicle/board", headers=VEHICLE, content=b"not json").status_code
        == 422
    )
    assert (
        client.post("/api/v1/vehicle/board", headers=VEHICLE, content=b"x" * 2048).status_code
        == 413
    )
    assert client.post("/api/v1/vehicle/autopilot/reboot", headers=VEHICLE).status_code == 404
    assert (
        client.post("/api/v1/vehicle/autopilot/start", headers=VEHICLE, content=b"{}").status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/vehicle/firmware",
            headers=VEHICLE,
            json={"vehicle": "sub", "channel": "stable"},
        ).status_code
        == 422
    )


def test_vehicle_disabled_by_default(tmp_path):
    with TestClient(
        create_app(Settings(mode="mock", allowed_hosts=["testserver"], state_dir=str(tmp_path)))
    ) as c:
        assert c.get("/api/v1/vehicle").json()["enabled"] is False
        assert (
            c.post("/api/v1/vehicle/board", headers=VEHICLE, json={"kind": "sitl"}).status_code
            == 403
        )


def test_stream_request_only_while_position_missing():
    now = [0.0]
    client = MavlinkClient(1, clock=lambda: now[0])
    sent = []
    conn = SimpleNamespace(mav=SimpleNamespace(request_data_stream_send=lambda *a: sent.append(a)))
    client._request_streams(conn)
    assert sent == []  # no autopilot yet
    client.stats.record("HEARTBEAT", 1, 1, {"autopilot": 3}, 3)
    client._request_streams(conn)
    client._request_streams(conn)  # rate limited
    assert sent == [(1, 1, 0, 4, 1)]
    now[0] = 6.0
    client.stats.record("GLOBAL_POSITION_INT", 1, 1, {"lat": 0, "lon": 0, "relative_alt": 0})
    client._request_streams(conn)
    assert len(sent) == 1  # streams flowing: nothing more is sent


def test_user_units_use_explicit_state_path():
    """%S is ~/.config for user units on systemd 249 (Ubuntu 22.04, the RDK); found on target."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    for name in ("rdk-mavlink-router.service", "rdk-sitl.service"):
        unit = (root / "services/user" / name).read_text()
        assert "%S" not in unit and "%h/.local/state/rdk-platform/" in unit
