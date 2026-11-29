"""Video Streams: config validation, manager, routes, camera conflict and the worker."""

import importlib.util
import json
import sys
import threading
import time
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.state import StateDir
from app.adapters.video import (
    VideoConfig,
    VideoError,
    VideoManager,
    worker_config,
)
from app.config.settings import Settings
from app.main import create_app

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://localhost:8088"
VIDEO = {"origin": ORIGIN, "x-rdk-request": "video-control"}
CAMERA = {"origin": ORIGIN, "x-rdk-request": "camera-control"}
LEFT = {
    "id": "left",
    "width": 640,
    "height": 480,
    "fps": 30,
    "bitrate_kbps": 1500,
    "destinations": ["192.168.1.173:5600"],
}


# ----- config -----------------------------------------------------------------
@pytest.mark.parametrize(
    "stream",
    [
        LEFT | {"width": 1920, "height": 1080},
        LEFT | {"destinations": ["999.1.1.1:5600"]},
        LEFT | {"destinations": ["192.168.1.2:80"]},
        LEFT | {"destinations": ["0.0.0.0:5600"]},
        LEFT | {"destinations": ["224.1.1.1:5600"]},
        LEFT | {"destinations": ["host.example:5600"]},
        LEFT | {"destinations": ["192.168.1.2:5600", "192.168.1.2:5600"]},
        LEFT | {"destinations": [f"10.0.0.{i}:5600" for i in range(5)]},
        LEFT | {"bitrate_kbps": 20000},
        LEFT | {"fps": 60},
        LEFT | {"id": "middle"},
        LEFT | {"extra": 1},
    ],
)
def test_invalid_streams_rejected(stream):
    with pytest.raises(ValueError):
        VideoConfig.model_validate({"streams": [stream]})


def test_one_stream_per_camera_and_worker_view():
    with pytest.raises(ValueError):
        VideoConfig.model_validate({"streams": [LEFT, LEFT]})
    config = VideoConfig.model_validate(
        {
            "streams": [
                LEFT,
                LEFT | {"id": "right", "destinations": []},
            ]
        }
    )
    view = worker_config(config)
    # The right stream has no destination, so the worker never opens that camera.
    assert [(s["id"], s["camera"]) for s in view["streams"]] == [("left", 0)]


# ----- manager (native unit control with a fake systemctl) ---------------------
class FakeUnit:
    def __init__(self, state="inactive"):
        self.state, self.actions = state, []

    def status(self):
        return {"state": self.state, "pid": 99 if self.state == "active" else None}

    def act(self, action, rate_limit=True):
        self.actions.append(action)
        self.state = "inactive" if action == "stop" else "active"
        return self.status()


class FakeCamera:
    def __init__(self, state="inactive"):
        self.state = state

    def status(self):
        return {"state": self.state}


@pytest.fixture
def manager(tmp_path):
    return VideoManager(True, StateDir(tmp_path), unit=FakeUnit(), camera=FakeCamera())


def test_start_needs_a_stream_and_a_free_camera(manager, tmp_path):
    with pytest.raises(VideoError, match="Add a stream"):
        manager.act("start")
    manager.set_config(VideoConfig.model_validate({"streams": [LEFT]}))
    manager.camera.state = "active"
    with pytest.raises(VideoError, match="camera is in use"):
        manager.act("start")
    manager.camera.state = "inactive"
    assert manager.act("start")["unit"]["state"] == "active"
    worker = json.loads((tmp_path / "video-worker.json").read_text())
    assert worker["streams"][0]["camera"] == 0
    assert oct((tmp_path / "video-worker.json").stat().st_mode & 0o777) == "0o600"


def test_saving_while_running_restarts_the_worker(manager):
    manager.set_config(VideoConfig.model_validate({"streams": [LEFT]}))
    manager.act("start")
    manager.set_config(VideoConfig.model_validate({"streams": [LEFT | {"fps": 15}]}))
    assert manager.unit.actions == ["start", "restart"]


def test_worker_status_must_be_fresh_and_from_the_running_pid(manager, tmp_path):
    manager.unit.state = "active"
    status = {"pid": 99, "updated": time.time(), "streams": {"left": {"state": "streaming"}}}
    (tmp_path / "video-status.json").write_text(json.dumps(status))
    assert manager.status()["worker"]["streams"]["left"]["state"] == "streaming"
    (tmp_path / "video-status.json").write_text(json.dumps(status | {"pid": 7}))
    assert manager.status()["worker"] is None
    (tmp_path / "video-status.json").write_text(json.dumps(status | {"updated": 1}))
    assert manager.status()["worker"] is None


def test_disabled_video_refuses_writes(tmp_path):
    manager = VideoManager(False, StateDir(tmp_path), unit=FakeUnit(), camera=FakeCamera())
    with pytest.raises(VideoError) as error:
        manager.set_config(VideoConfig.model_validate({"streams": [LEFT]}))
    assert error.value.status == 403


# ----- routes (mock mode) -------------------------------------------------------
@pytest.fixture
def api(tmp_path):
    settings = Settings(
        mode="mock",
        allowed_hosts=["testserver"],
        video={"enabled": True},
        camera_control_enabled=True,
        state_dir=str(tmp_path),
    )
    with TestClient(create_app(settings)) as c:
        yield c


def test_api_flow_and_camera_conflict_both_ways(api):
    assert api.post("/api/v1/video/start", headers=VIDEO).status_code == 409
    assert (
        api.post("/api/v1/video/config", headers=VIDEO, json={"streams": [LEFT]}).status_code == 200
    )
    started = api.post("/api/v1/video/start", headers=VIDEO).json()
    assert started["worker"]["streams"]["left"]["state"] == "streaming"
    assert api.post("/api/v1/camera/control/start", headers=CAMERA).status_code == 409
    assert api.post("/api/v1/video/stop", headers=VIDEO).status_code == 200
    assert api.post("/api/v1/camera/control/start", headers=CAMERA).status_code == 200
    r = api.post("/api/v1/video/start", headers=VIDEO)
    assert r.status_code == 409 and "camera is in use" in r.json()["detail"]


def test_api_validation_errors_are_json(api):
    r = api.post(
        "/api/v1/video/config",
        headers=VIDEO,
        json={"streams": [LEFT | {"width": 1920, "height": 1080}]},
    )
    assert r.status_code == 422
    assert "not supported" in r.json()["detail"][0]["msg"]


@pytest.mark.parametrize("headers", [{}, {"origin": ORIGIN}, CAMERA])
def test_api_writes_need_origin_and_video_header(api, headers):
    assert (
        api.post("/api/v1/video/config", headers=headers, json={"streams": [LEFT]}).status_code
        == 403
    )
    assert api.get("/api/v1/video").json()["config"]["streams"] == []


def test_client_address_comes_from_nginx_only(api):
    assert api.get("/api/v1/video").json()["client_address"] is None  # testclient peer
    from app.api.video import client_address

    def request(peer, real=None):
        headers = {"x-real-ip": real} if real else {}
        return types.SimpleNamespace(client=types.SimpleNamespace(host=peer), headers=headers)

    assert client_address(request("127.0.0.1", "192.168.1.173")) == "192.168.1.173"
    assert client_address(request("192.168.1.50", "10.9.9.9")) == "192.168.1.50"
    assert client_address(request("127.0.0.1", "not-an-ip")) is None
    assert client_address(request("127.0.0.1")) is None


# ----- worker (scripts/video_stream.py) with a fake hobot_vio and ffmpeg ---------
def load_worker():
    spec = importlib.util.spec_from_file_location("video_stream", ROOT / "scripts/video_stream.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeSrcampy:
    fail_open = False

    class Camera:
        def open_cam(self, pipe, index, fps, widths, heights):
            return -1 if FakeSrcampy.fail_open else 0

        def close_cam(self):
            FakeSrcampy.closed.append("cam")

    class Encoder:
        def encode(self, chn, kind, w, h, kbps):
            return 0

        def get_img(self):
            time.sleep(0.01)
            return b"\x00\x00\x00\x01\x67" + b"x" * 995

        def close(self):
            FakeSrcampy.closed.append("enc")

    closed: list = []

    @staticmethod
    def bind(cam, enc):
        return 0

    @staticmethod
    def unbind(cam, enc):
        return 0


@pytest.fixture
def worker(monkeypatch, tmp_path):
    fake = types.ModuleType("hobot_vio")
    fake.libsrcampy = FakeSrcampy
    monkeypatch.setitem(sys.modules, "hobot_vio", fake)
    FakeSrcampy.fail_open, FakeSrcampy.closed = False, []
    module = load_worker()
    out = tmp_path / "ffmpeg.out"
    script = tmp_path / "fake-ffmpeg"
    script.write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/ffmpeg.args\nexec cat > {out}\n')
    script.chmod(0o755)
    monkeypatch.setattr(module, "FFMPEG", str(script))
    monkeypatch.setattr(module, "RETRY_SECONDS", 0.2)
    return module, tmp_path


def test_worker_streams_reports_and_stops_cleanly(worker):
    module, tmp = worker
    config = {
        "id": "left",
        "camera": 0,
        "width": 640,
        "height": 480,
        "fps": 30,
        "bitrate_kbps": 1500,
        "destinations": ["192.168.1.173:5600", "10.0.0.2:5601"],
    }
    stop = threading.Event()
    stream = module.Stream(config, stop, 0)
    stream.start()
    deadline = time.time() + 5
    while time.time() < deadline and stream.fps == 0:
        time.sleep(0.05)
    assert stream.snapshot()["state"] == "streaming" and stream.fps > 10
    stop.set()
    stream.join(timeout=5)
    assert stream.snapshot()["state"] == "stopped"
    assert FakeSrcampy.closed == ["enc", "cam"]
    args = (tmp / "ffmpeg.args").read_text()
    assert "-c copy" in args and "rtp://192.168.1.173:5600?pkt_size=1200" in args
    assert "rtp://10.0.0.2:5601" in args
    assert (tmp / "ffmpeg.out").read_bytes().startswith(b"\x00\x00\x00\x01\x67")


def test_worker_reports_camera_errors_and_retries(worker):
    module, _ = worker
    FakeSrcampy.fail_open = True
    stop = threading.Event()
    config = {
        "id": "right",
        "camera": 1,
        "width": 640,
        "height": 480,
        "fps": 30,
        "bitrate_kbps": 1500,
        "destinations": ["192.168.1.173:5600"],
    }
    stream = module.Stream(config, stop, 0)
    stream.start()
    time.sleep(0.5)
    snap = stream.snapshot()
    assert snap["state"] in ("error", "starting") and "could not open" in (snap["error"] or "")
    FakeSrcampy.fail_open = False
    deadline = time.time() + 5
    while time.time() < deadline and stream.snapshot()["state"] != "streaming":
        time.sleep(0.05)
    assert stream.snapshot()["state"] == "streaming"
    stop.set()
    stream.join(timeout=5)


def test_worker_main_writes_status_without_streams(worker):
    module, tmp = worker
    config = tmp / "video-worker.json"
    config.write_text(json.dumps({"streams": []}))
    assert module.main(["video_stream.py", str(config)]) == 0
    status = json.loads((tmp / "video-status.json").read_text())
    assert status["error"] == "No enabled streams"
