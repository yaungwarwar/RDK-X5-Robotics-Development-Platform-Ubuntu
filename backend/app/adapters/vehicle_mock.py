"""Deterministic vehicle doubles for mock mode and browser tests (v0.3.0)."""

import time

from app.adapters.mavlink_client import MessageStats, summarize
from app.adapters.sitl import CHANNELS, DEFAULT_FRAME, FRAMES, VEHICLES
from app.adapters.vehicle import (
    BAUDS,
    ROUTER_UNIT,
    SITL_UNIT,
    Board,
    SitlChoice,
    VehicleError,
    endpoints,
)

MOCK_SERIAL = {
    "kind": "serial",
    "path": "/dev/serial/by-id/usb-MOCK_FC-if00",
    "name": "usb-MOCK_FC-if00",
    "interface": "usb",
}


def _unit(name, state):
    return {
        "enabled": True,
        "unit": name,
        "managed": True,
        "state": state,
        "sub_state": "running" if state == "active" else "dead",
        "pid": 4343 if state == "active" else None,
        "reason": None,
        "last_action": None,
    }


class MockVehicleManager:
    mode = "mock"

    def __init__(self, settings):
        self.v = settings.vehicle
        self.board = Board()
        self.sitl = SitlChoice()
        self.firmware = None
        self.router_state = "inactive"
        self.sitl_state = "inactive"

    @property
    def running(self):
        return self.router_state == "active"

    def home(self):
        h = self.v.sitl_home
        return self.sitl.home or [h.lat, h.lng, h.alt, h.hdg]

    def status(self):
        return {
            "enabled": self.v.enabled,
            "board": self.board.model_dump(),
            "boards": [
                {"kind": "none", "path": None, "name": "No autopilot"},
                {"kind": "sitl", "path": None, "name": "SITL"},
                MOCK_SERIAL,
            ],
            "bauds": list(BAUDS),
            "sitl": {
                **self.sitl.model_dump(),
                "home": self.home(),
                "enabled": True,
                "vehicles": list(VEHICLES),
                "channels": list(CHANNELS),
                "frames": {k: list(v) for k, v in FRAMES.items()},
                "firmware": self.firmware,
                "install": {
                    "state": "installed" if self.firmware else "idle",
                    "message": "Successfully installed new firmware (MOCK)"
                    if self.firmware
                    else None,
                    "started_at": None,
                },
            },
            "router": _unit(ROUTER_UNIT, self.router_state),
            "sitl_service": _unit(SITL_UNIT, self.sitl_state),
            "endpoints": endpoints(self.v),
        }

    def _require(self):
        if not self.v.enabled:
            raise VehicleError("Vehicle control is disabled in configuration", 403)

    def set_board(self, board):
        self._require()
        if board.kind == "serial" and board.device != MOCK_SERIAL["path"]:
            raise VehicleError("Serial device is not among the discovered boards", 422)
        self.router_state = self.sitl_state = "inactive"
        self.board = board if board.kind == "serial" else Board(kind=board.kind)
        return self.status()

    def set_sitl(self, choice):
        self._require()
        if choice.frame not in FRAMES[choice.vehicle]:
            raise VehicleError("Frame does not match the vehicle type", 422)
        self.sitl = choice
        return self.status() | {"restarted": self.sitl_state == "active"}

    def install_firmware(self, vehicle, channel):
        self._require()
        if self.sitl_state == "active":
            raise VehicleError("Stop the autopilot before installing firmware", 409)
        if vehicle != self.sitl.vehicle:
            self.sitl = SitlChoice(vehicle=vehicle, channel=channel, frame=DEFAULT_FRAME[vehicle])
        else:
            self.sitl.channel = channel
        self.firmware = {
            "vehicle": vehicle,
            "channel": channel,
            "version": "MOCK 4.7.3",
            "platform": "MOCK",
        }
        return self.status()

    def resume(self):
        return None

    def autopilot(self, action):
        self._require()
        if action not in ("start", "stop", "restart"):
            raise VehicleError("Unknown autopilot action", 404)
        if action == "stop":
            self.router_state = self.sitl_state = "inactive"
            return self.status()
        if self.board.kind == "none":
            raise VehicleError("Choose a board first (CHANGE BOARD)", 409)
        if self.board.kind == "sitl" and not self.firmware:
            raise VehicleError("Install SITL firmware first", 409)
        self.router_state = "active"
        self.sitl_state = "active" if self.board.kind == "sitl" else "inactive"
        return self.status()


class MockMavlink:
    """Synthesises a hovering copter at Kawachi while the mock autopilot runs."""

    mode = "mock"

    def __init__(self, manager, stale_after=5.0, clock=time.time):
        self.manager, self.stale_after, self.clock = manager, stale_after, clock
        self.stats = MessageStats(clock)
        self.enabled = True

    def start(self):
        pass

    def stop(self):
        pass

    def _feed(self):
        if not self.manager.running:
            return
        lat, lng, _, _ = self.manager.home()
        self.stats.record(
            "HEARTBEAT",
            1,
            1,
            {
                "type": 2,
                "autopilot": 3,
                "base_mode": 89,
                "custom_mode": 4,
                "system_status": 4,
                "mavlink_version": 3,
            },
            3,
        )
        self.stats.record("GPS_RAW_INT", 1, 1, {"fix_type": 6, "satellites_visible": 10})
        self.stats.record(
            "GLOBAL_POSITION_INT",
            1,
            1,
            {"lat": int(lat * 1e7), "lon": int(lng * 1e7), "relative_alt": 0, "hdg": 0},
        )
        self.stats.record("SYS_STATUS", 1, 1, {"voltage_battery": 12600, "battery_remaining": 100})
        self.stats.record("EKF_STATUS_REPORT", 1, 1, {"flags": 831})

    def summary(self):
        self._feed()
        from pymavlink.dialects.v20 import ardupilotmega

        return summarize(
            self.stats, self.stale_after, ardupilotmega.enums, lambda hb: "GUIDED", self.clock
        )

    def inspector(self):
        self._feed()
        return self.stats.inspector() | {"enabled": True, "error": None}
