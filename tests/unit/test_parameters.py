"""Autopilot Parameters and Vehicle Setup: store, real UDP MAVLink exchange, API guards."""

import socket
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.adapters.mavlink_client import MavlinkClient
from app.adapters.parameters import (
    CMD_PREFLIGHT_CALIBRATION,
    ParameterError,
    ParameterStore,
    StatusLog,
)
from app.config.settings import Settings
from app.main import create_app

ORIGIN = "http://localhost:8088"
VEHICLE = {"origin": ORIGIN, "x-rdk-request": "vehicle-control"}


# ----- store ------------------------------------------------------------------
def test_store_keeps_list_index_when_a_set_echo_arrives():
    store = ParameterStore()
    store.update(b"RTL_ALT\x00\x00", 1500.0, 4, 2, 0, (1, 1))
    store.update("FRAME_CLASS", 1.0, 2, 2, 1, (1, 1))
    store.update("RTL_ALT", 2000.0, 4, 2, 65535, (1, 1))
    entry = store.get("RTL_ALT")
    assert entry["value"] == 2000 and isinstance(entry["value"], int) and entry["index"] == 0
    snap = store.snapshot()
    assert snap["complete"] and [p["name"] for p in snap["parameters"]] == [
        "FRAME_CLASS",
        "RTL_ALT",
    ]


def test_store_rejects_bad_names_and_resets_on_new_autopilot():
    store = ParameterStore()
    store.update("bad name", 1.0, 9, 1, 0, (1, 1))
    assert store.snapshot()["received"] == 0
    store.update("A", 1.0, 9, 1, 0, (1, 1))
    store.update("B", 1.0, 9, 1, 0, (2, 1))
    assert [p["name"] for p in store.snapshot()["parameters"]] == ["B"]


def test_status_log_is_bounded_and_incremental():
    log = StatusLog(size=3)
    for i in range(5):
        log.add(f"line {i}", 4)
    lines = log.recent()
    assert [x["text"] for x in lines] == ["line 2", "line 3", "line 4"]
    assert lines[0]["severity"] == "warning"
    assert [x["text"] for x in log.recent(after=lines[1]["seq"])] == ["line 4"]


# ----- real pymavlink over UDP ------------------------------------------------
class FakeAutopilot:
    """Minimal ArduPilot over UDP: heartbeats, parameter protocol, COMMAND_LONG acks.
    Drops two PARAM_VALUEs from the list on purpose to exercise missing-index recovery."""

    COUNT = 30
    DROP = {7, 23}

    def __init__(self, client_port, armed=False):
        from pymavlink.dialects.v20 import ardupilotmega as mav

        self.mav_mod = mav
        self.client_port = client_port
        self.armed = armed
        self.values = {f"PARAM_{i:02d}": float(i) for i in range(self.COUNT)}
        self.names = sorted(self.values)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.05)
        self.link = mav.MAVLink(None, srcSystem=1, srcComponent=1)
        self.stop = threading.Event()
        self.commands = []
        self.thread = threading.Thread(target=self.run, daemon=True)

    def send(self, msg):
        self.sock.sendto(msg.pack(self.link), ("127.0.0.1", self.client_port))

    def param(self, name, index):
        return self.link.param_value_encode(name.encode(), self.values[name], 9, self.COUNT, index)

    def run(self):
        last_hb = 0.0
        while not self.stop.is_set():
            if time.time() - last_hb > 0.2:
                base = 217 if self.armed else 89
                self.send(self.link.heartbeat_encode(2, 3, base, 4, 4))
                last_hb = time.time()
            try:
                data = self.sock.recv(2048)
            except OSError:
                continue
            for msg in self.link.parse_buffer(data) or []:
                kind = msg.get_type()
                if kind == "PARAM_REQUEST_LIST":
                    for i, name in enumerate(self.names):
                        if i not in self.DROP:
                            self.send(self.param(name, i))
                elif kind == "PARAM_REQUEST_READ":
                    self.send(self.param(self.names[msg.param_index], msg.param_index))
                elif kind == "PARAM_SET":
                    name = msg.param_id
                    self.values[name] = msg.param_value
                    self.send(self.param(name, 65535))
                elif kind == "COMMAND_LONG":
                    self.commands.append((msg.command, msg.param1, msg.param5))
                    self.send(self.link.command_ack_encode(msg.command, 0))
                    self.send(self.link.statustext_encode(6, b"Calibration successful"))

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(timeout=2)
        self.sock.close()


def free_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def wait(predicate, timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def native():
    port = free_port()
    client = MavlinkClient(port, stale_after=5.0)
    client.start()
    yield client, port
    client.stop()


def test_real_udp_parameter_list_set_and_command(native):
    client, port = native
    with FakeAutopilot(port) as fake:
        assert wait(lambda: client.stats.autopilot == (1, 1))
        client.refresh_parameters()
        # Two indices were dropped; the client re-requests them after a quiet gap.
        assert wait(lambda: client.parameters()["complete"], timeout=10)
        snap = client.parameters()
        assert snap["received"] == FakeAutopilot.COUNT and snap["count"] == FakeAutopilot.COUNT

        result = client.set_parameter("PARAM_05", 42.5)
        assert result == {"name": "PARAM_05", "value": 42.5, "accepted": True}
        assert fake.values["PARAM_05"] == 42.5
        assert client.params.get("PARAM_05")["index"] == 5

        client.command("calibrate-level")
        assert wait(lambda: fake.commands == [(CMD_PREFLIGHT_CALIBRATION, 0, 2)])
        assert wait(
            lambda: any(
                line["text"] == "Calibration successful" for line in client.statustext()["lines"]
            )
        )
        assert wait(lambda: any(line["source"] == "ack" for line in client.statustext()["lines"]))


def test_real_udp_commands_refused_while_armed(native):
    client, port = native
    with FakeAutopilot(port, armed=True) as fake:
        assert wait(lambda: client.stats.autopilot == (1, 1))
        with pytest.raises(ParameterError) as error:
            client.command("reboot")
        assert error.value.status == 409
        time.sleep(0.3)
        assert fake.commands == []


def test_set_unknown_parameter_and_no_autopilot(native):
    client, port = native
    with pytest.raises(ParameterError) as error:
        client.refresh_parameters()
    assert error.value.status == 409
    with FakeAutopilot(port):
        assert wait(lambda: client.stats.autopilot == (1, 1))
        with pytest.raises(ParameterError) as error:
            client.set_parameter("NOT_LOADED", 1)
        assert error.value.status == 404
        with pytest.raises(ParameterError) as error:
            client.set_parameter("bad", 1)
        assert error.value.status == 422


# ----- API (mock mode) --------------------------------------------------------
@pytest.fixture
def api(tmp_path):
    settings = Settings(
        mode="mock",
        allowed_hosts=["testserver"],
        vehicle={"enabled": True},
        state_dir=str(tmp_path),
    )
    with TestClient(create_app(settings)) as c:
        yield c


def start_mock_autopilot(api):
    api.post("/api/v1/vehicle/board", headers=VEHICLE, json={"kind": "sitl"})
    api.post(
        "/api/v1/vehicle/firmware", headers=VEHICLE, json={"vehicle": "copter", "channel": "stable"}
    )
    assert api.post("/api/v1/vehicle/autopilot/start", headers=VEHICLE).status_code == 200


def test_api_parameter_flow(api):
    assert api.post("/api/v1/parameters/refresh", headers=VEHICLE).status_code == 409
    start_mock_autopilot(api)
    snap = api.post("/api/v1/parameters/refresh", headers=VEHICLE).json()
    assert snap["complete"] and snap["received"] > 30
    assert api.get("/api/v1/parameters").json()["received"] == snap["received"]
    r = api.post("/api/v1/parameters/set", headers=VEHICLE, json={"name": "RTL_ALT", "value": 2000})
    assert r.json() == {"name": "RTL_ALT", "value": 2000, "accepted": True}
    assert api.post("/api/v1/vehicle/command/reboot", headers=VEHICLE).json()["sent"] is True
    texts = [x["text"] for x in api.get("/api/v1/vehicle/statustext").json()["lines"]]
    assert "Reboot autopilot: sent" in texts and "Rebooting (MOCK)" in texts
    assert api.post("/api/v1/vehicle/command/format-sd", headers=VEHICLE).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"name": "rtl_alt", "value": 1},
        {"name": "RTL_ALT", "value": "1"},
        {"name": "RTL_ALT", "value": True},
        {"name": "RTL_ALT"},
        {"name": "A" * 17, "value": 1},
        {"name": "RTL_ALT", "value": 1, "extra": 1},
    ],
)
def test_api_parameter_body_validation(api, body):
    start_mock_autopilot(api)
    api.post("/api/v1/parameters/refresh", headers=VEHICLE)
    assert api.post("/api/v1/parameters/set", headers=VEHICLE, json=body).status_code == 422


@pytest.mark.parametrize(
    "path",
    ["/api/v1/parameters/refresh", "/api/v1/vehicle/command/reboot"],
)
@pytest.mark.parametrize(
    "headers",
    [{}, {"origin": ORIGIN}, {"origin": "http://evil.example", "x-rdk-request": "vehicle-control"}],
)
def test_api_writes_need_origin_and_header(api, path, headers):
    start_mock_autopilot(api)
    assert api.post(path, headers=headers).status_code == 403
    assert api.get("/api/v1/vehicle/statustext").json()["lines"] == []
