"""BlueOS-style Video Streams: configure and run hardware-encoded RTP/UDP H.264 streams.

The dashboard writes ``video.json`` into the state folder and starts or stops the
fixed user unit ``rdk-video.service`` (``scripts/video_stream.py``), which reports
progress in ``video-status.json``. The stereo camera can be opened by only one
program, so streaming is refused while the camera power unit (ROS2 ``mipi_cam``)
runs, and the camera route refuses to start while streaming.
"""

import ipaddress
import json
import re
import time

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from app.adapters.state import StateError
from app.adapters.unit_control import ControlError, UnitControl

UNIT = "rdk-video.service"
CONFIG = "video.json"
WORKER_CONFIG = "video-worker.json"  # read by scripts/video_stream.py via rdk-video.service
STATUS = "video-status.json"
STATUS_STALE = 5.0
CAMERAS = {"left": 0, "right": 1}
# Output sizes verified on the X5 stereo sensor (1088x1280); the scaler cannot upscale.
SIZES = [(640, 480), (544, 640), (720, 1280), (1088, 1280)]
DEST = re.compile(r"^(\d{1,3}(?:\.\d{1,3}){3}):(\d{1,5})$")


class VideoError(ControlError):
    pass


class StreamConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(pattern=r"^(left|right)$")
    width: int
    height: int
    fps: int = Field(default=30, ge=5, le=30)
    bitrate_kbps: int = Field(default=1500, ge=300, le=8000)
    destinations: list[str] = Field(default_factory=list, max_length=4)
    enabled: bool = True

    @field_validator("destinations")
    @classmethod
    def destinations_ok(cls, values):
        for value in values:
            match = DEST.match(value)
            if not match:
                raise ValueError("destinations are IPv4:port, for example 192.168.1.10:5600")
            address = ipaddress.IPv4Address(match.group(1))
            port = int(match.group(2))
            if address.is_unspecified or address.is_multicast or str(address) == "255.255.255.255":
                raise ValueError(f"{value}: not a usable destination address")
            if not 1024 <= port <= 65535:
                raise ValueError(f"{value}: port must be 1024-65535")
        if len(set(values)) != len(values):
            raise ValueError("duplicate destination")
        return values

    @model_validator(mode="after")
    def size_supported(self):
        if (self.width, self.height) not in SIZES:
            raise ValueError(f"size {self.width}x{self.height} is not supported")
        return self


class VideoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    streams: list[StreamConfig] = Field(default_factory=list, max_length=2)

    @field_validator("streams")
    @classmethod
    def one_per_camera(cls, values):
        ids = [s.id for s in values]
        if len(set(ids)) != len(ids):
            raise ValueError("one stream per camera")
        return values


def worker_config(config: VideoConfig):
    """The worker's view: camera index added, only enabled streams with destinations."""
    return {
        "streams": [
            s.model_dump() | {"camera": CAMERAS[s.id]}
            for s in config.streams
            if s.enabled and s.destinations
        ]
    }


class VideoManager:
    mode = "native"

    def __init__(self, enabled, state, unit=None, camera=None, clock=time.time):
        self.enabled = enabled
        self.state = state
        self.unit = unit or UnitControl(
            UNIT,
            enabled,
            actions=("start", "stop", "restart"),
            disabled_reason="Video streaming is disabled in configuration",
        )
        self.unit.error_class = VideoError
        self.unit.label = "Video"
        self.camera = camera  # CameraControl: the ROS2 camera unit competes for the sensor
        self.clock = clock

    # ----- config -----
    def config(self) -> VideoConfig:
        try:
            return VideoConfig.model_validate(self.state.read_json(CONFIG, {}) or {})
        except (ValidationError, StateError):
            return VideoConfig()

    def set_config(self, config: VideoConfig):
        if not self.enabled:
            raise VideoError("Video streaming is disabled in configuration", 403)
        self.state.write_json(WORKER_CONFIG, worker_config(config))
        self.state.write_json(CONFIG, config.model_dump())
        if self.active():
            self.unit.act("restart", rate_limit=False)
        return self.status()

    # ----- unit -----
    def active(self):
        return self.unit.status()["state"] in ("active", "activating", "reloading")

    def _camera_busy(self):
        if self.camera is None:
            return False
        return self.camera.status().get("state") in ("active", "activating")

    def act(self, action):
        if action not in ("start", "stop"):
            raise VideoError("Unknown video action", 404)
        if action == "start":
            if not worker_config(self.config())["streams"]:
                raise VideoError("Add a stream with at least one destination first", 409)
            if self._camera_busy():
                raise VideoError(
                    "The camera is in use by the ROS2 camera service; turn it off first", 409
                )
            # Rewrite the worker file so it always matches the saved config.
            self.state.write_json(WORKER_CONFIG, worker_config(self.config()))
        self.unit.act(action)
        return self.status()

    def worker_status(self, unit):
        try:
            data = json.loads(self.state.path(STATUS).read_text())
        except (OSError, ValueError):
            return None
        fresh = self.clock() - float(data.get("updated", 0)) < STATUS_STALE
        if not fresh or (unit.get("pid") and data.get("pid") != unit["pid"]):
            return None
        return data

    def status(self):
        unit = self.unit.status()
        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "config": self.config().model_dump(),
            "unit": unit,
            "worker": self.worker_status(unit) if unit.get("state") == "active" else None,
            "camera_busy": self._camera_busy(),
            "sizes": [list(s) for s in SIZES],
            "cameras": list(CAMERAS),
        }


class MockVideoManager(VideoManager):
    """In-memory unit and synthetic worker status for mock mode and browser tests."""

    mode = "mock"

    class _Unit:
        def __init__(self, enabled):
            self.enabled = enabled
            self.state = "inactive"

        def status(self):
            return {
                "enabled": self.enabled,
                "unit": UNIT,
                "managed": True,
                "state": self.state,
                "sub_state": "running" if self.state == "active" else "dead",
                "pid": 4343 if self.state == "active" else None,
                "reason": None,
                "last_action": None,
            }

        def act(self, action, rate_limit=True):
            if not self.enabled:
                raise VideoError("Video streaming is disabled in configuration", 403)
            self.state = "inactive" if action == "stop" else "active"
            return self.status()

    def __init__(self, enabled, state, camera=None, clock=time.time):
        super().__init__(enabled, state, unit=self._Unit(enabled), camera=camera, clock=clock)

    def worker_status(self, unit):
        streams = worker_config(self.config())["streams"]
        return {
            "pid": 4343,
            "updated": self.clock(),
            "error": None,
            "streams": {
                s["id"]: {
                    "state": "streaming",
                    "error": None,
                    "frames": 900,
                    "fps": float(s["fps"]),
                    "kbps": round(s["bitrate_kbps"] * 0.6),
                    "started": self.clock() - 30,
                }
                for s in streams
            },
        }
