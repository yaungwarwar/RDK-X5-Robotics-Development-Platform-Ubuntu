"""REM-016: owner-enabled camera power control (the only write path)."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.adapters import camera_control as cc
from app.config.settings import Settings
from app.main import create_app

ROOT = Path(__file__).resolve().parents[2]


class FakeSystemd:
    def __init__(self, load="loaded", state="inactive", fail_action=False):
        self.load, self.state, self.fail_action = load, state, fail_action
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if argv[2] == "show":
            out = f"LoadState={self.load}\nActiveState={self.state}\nSubState=x\nMainPID={'77' if self.state == 'active' else '0'}\n"
            return SimpleNamespace(returncode=0, stdout=out, stderr="")
        if self.fail_action:
            return SimpleNamespace(returncode=1, stdout="", stderr="denied")
        self.state = "active" if argv[-2] == "start" else "inactive"
        return SimpleNamespace(returncode=0, stdout="", stderr="")


def control(fake, enabled=True, clock=None):
    times = iter(clock or range(0, 1000, 10))
    return cc.CameraControl(enabled, runner=fake, clock=lambda: next(times), uid=1000)


def test_fixed_argv_no_shell_and_user_manager_environment():
    fake = FakeSystemd()
    status = control(fake).act("start")
    argv, kwargs = fake.calls[-2]
    assert argv == ["/usr/bin/systemctl", "--user", "--no-block", "start", "rdk-camera.service"]
    assert "shell" not in kwargs and kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["env"]["XDG_RUNTIME_DIR"] == "/run/user/1000"
    assert kwargs["env"]["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/run/user/1000/bus"
    assert status["state"] == "active" and status["pid"] == 77


def test_stop_and_status_parsing():
    fake = FakeSystemd(state="active")
    status = control(fake).act("stop")
    assert fake.calls[-2][0][-2:] == ["stop", "rdk-camera.service"]
    assert status["state"] == "inactive" and status["pid"] is None


@pytest.mark.parametrize("action", ["restart", "enable", "start;reboot", ""])
def test_unknown_actions_rejected_without_command(action):
    fake = FakeSystemd()
    with pytest.raises(cc.CameraControlError) as error:
        control(fake).act(action)
    assert error.value.status == 404 and fake.calls == []


def test_disabled_control_runs_nothing():
    fake = FakeSystemd()
    ctl = control(fake, enabled=False)
    assert ctl.status()["reason"] == "Camera control is disabled in configuration"
    with pytest.raises(cc.CameraControlError) as error:
        ctl.act("start")
    assert error.value.status == 403 and fake.calls == []


def test_uninstalled_unit_refused():
    fake = FakeSystemd(load="not-found")
    with pytest.raises(cc.CameraControlError) as error:
        control(fake).act("start")
    assert error.value.status == 503
    assert all(call[0][2] == "show" for call in fake.calls)


def test_start_refused_while_unmanaged_camera_runs():
    fake = FakeSystemd()
    with pytest.raises(cc.CameraControlError, match="outside dashboard control") as error:
        control(fake).act("start", camera_node_present=True)
    assert error.value.status == 409
    assert all(call[0][2] == "show" for call in fake.calls)


def test_rate_limit_between_actions():
    fake = FakeSystemd()
    ctl = control(fake, clock=[0.0, 1.0, 10.0])
    ctl.act("start")
    with pytest.raises(cc.CameraControlError) as error:
        ctl.act("stop")
    assert error.value.status == 429
    ctl.act("stop")


def test_rejected_request_reported():
    with pytest.raises(cc.CameraControlError) as error:
        control(FakeSystemd(fail_action=True)).act("start")
    assert error.value.status == 502


def test_systemd_unavailable_status_is_explicit():
    def broken(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 5)

    status = control(broken).status()
    assert status["managed"] is False and "timed out" in status["reason"]


ORIGIN = "http://localhost:8088"
HEADERS = {"origin": ORIGIN, "x-rdk-request": "camera-control"}


@pytest.fixture
def client():
    settings = Settings(mode="mock", allowed_hosts=["testserver"], camera_control_enabled=True)
    with TestClient(create_app(settings)) as c:
        yield c


def test_api_toggle_in_mock_mode(client):
    assert client.get("/api/v1/camera/control").json()["state"] == "inactive"
    assert client.post("/api/v1/camera/control/start", headers=HEADERS).json()["state"] == "active"
    assert client.get("/api/v1/camera/control").json()["state"] == "active"
    assert client.post("/api/v1/camera/control/stop", headers=HEADERS).json()["state"] == "inactive"


@pytest.mark.parametrize(
    "headers, code",
    [
        ({}, 403),
        ({"origin": ORIGIN}, 403),
        ({"x-rdk-request": "camera-control"}, 403),
        ({"origin": "http://evil.example", "x-rdk-request": "camera-control"}, 403),
        ({"origin": ORIGIN, "x-rdk-request": "other"}, 403),
    ],
)
def test_api_requires_same_origin_and_control_header(client, headers, code):
    assert client.post("/api/v1/camera/control/start", headers=headers).status_code == code
    assert client.get("/api/v1/camera/control").json()["state"] == "inactive"


def test_api_rejects_body_unknown_action_and_other_methods(client):
    assert (
        client.post("/api/v1/camera/control/start", headers=HEADERS, content=b"x").status_code
        == 400
    )
    assert client.post("/api/v1/camera/control/restart", headers=HEADERS).status_code == 404
    for method in ("put", "delete", "patch"):
        assert getattr(client, method)("/api/v1/camera/control/start").status_code == 405
    assert client.post("/api/v1/system").status_code == 405  # everything else stays read-only


def test_api_disabled_by_default():
    settings = Settings(mode="mock", allowed_hosts=["testserver"])
    with TestClient(create_app(settings)) as c:
        assert c.get("/api/v1/camera/control").json()["enabled"] is False
        assert c.post("/api/v1/camera/control/start", headers=HEADERS).status_code == 403


def test_shipped_configuration_and_unit():
    for name, expected in [("rdkx5.yaml", True), ("mock.yaml", True), ("default.yaml", False)]:
        assert (
            json.loads((ROOT / "config" / name).read_text())["camera_control_enabled"] is expected
        )
    unit = (ROOT / "services/rdk-camera.service").read_text()
    assert "mipi_cam_dual_channel.launch.py" in unit and "KillSignal=SIGINT" in unit
    assert "[Install]" not in unit  # never enabled at boot
    for name in ("nginx.conf", "nginx.lan.conf"):
        conf = (ROOT / "frontend" / name).read_text()
        assert '"POST:/api/v1/camera/control/start" 1;' in conf
        assert '"POST:/api/v1/camera/control/stop" 1;' in conf
        assert "if ($rdk_method_allowed = 0) { return 405; }" in conf
