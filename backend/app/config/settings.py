import json
import os
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ROOT = Path(__file__).resolve().parents[3]
# "testserver" is Starlette's in-process TestClient host; it is not reachable on a network.
LOCAL_HOSTS = {"localhost", "127.0.0.1", "testserver"}
DEVICE_PATTERN = r"/dev/(tty[A-Za-z0-9]+|serial/by-id/[A-Za-z0-9_.:+-]+)"


def _absolute_path(value: str) -> str:
    if not re.fullmatch(r"/[a-zA-Z0-9_./-]*", value) or ".." in Path(value).parts:
        raise ValueError("only absolute local paths allowed")
    return value


class AuthSettings(BaseModel):
    """Single-operator login guarding every write path (v0.3.0)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool = False
    session_hours: float = Field(default=12.0, ge=0.25, le=168.0)


class HomePosition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    # Drone Field Kawachi, the course's SITL start position.
    lat: float = Field(default=35.879129, ge=-90.0, le=90.0)
    lng: float = Field(default=140.339683, ge=-180.0, le=180.0)
    alt: float = Field(default=7.0, ge=-500.0, le=9000.0)
    hdg: float = Field(default=0.0, ge=0.0, lt=360.0)


class VehicleSettings(BaseModel):
    """BlueOS-like MAVLink server, autopilot board and SITL manager (v0.3.0)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool = False
    router_binary: str = "/usr/bin/mavlink-routerd"
    # 0.0.0.0 exposes MAVLink to the hotspot/LAN like BlueOS; 127.0.0.1 keeps it local.
    gcs_bind: Literal["0.0.0.0", "127.0.0.1"] = "0.0.0.0"
    gcs_udp_port: int = Field(default=14550, ge=1024, le=65535)
    # Extra UDP server ports so several apps can run beside the GCS.
    app_udp_ports: list[int] = [14551, 14552, 14553]
    tcp_port: int = Field(default=5777, ge=1024, le=65535)
    backend_udp_port: int = Field(default=14560, ge=1024, le=65535)
    sitl_tcp_port: int = Field(default=5760, ge=1024, le=65535)
    uart_devices: list[str] = []
    sitl_enabled: bool = True
    sitl_home: HomePosition = HomePosition()
    heartbeat_stale_seconds: float = Field(default=5.0, ge=1.0, le=60.0)

    @field_validator("router_binary")
    @classmethod
    def binary(cls, value):
        return _absolute_path(value)

    @field_validator("uart_devices")
    @classmethod
    def uarts(cls, values):
        if len(values) > 8 or any(not re.fullmatch(DEVICE_PATTERN, v) for v in values):
            raise ValueError("at most eight explicit /dev/tty* or /dev/serial/by-id/* devices")
        return values

    @field_validator("app_udp_ports")
    @classmethod
    def app_ports(cls, values):
        if len(values) > 8 or any(not 1024 <= p <= 65535 for p in values):
            raise ValueError("at most eight app UDP ports in 1024-65535")
        return values

    @model_validator(mode="after")
    def distinct_ports(self):
        ports = [self.gcs_udp_port, *self.app_udp_ports, self.backend_udp_port]
        if len(set(ports)) != len(ports):
            raise ValueError("MAVLink UDP ports must be distinct")
        if self.tcp_port == self.sitl_tcp_port:
            raise ValueError("router TCP port and SITL TCP port must differ")
        return self


class VideoSettings(BaseModel):
    """BlueOS-style Video Streams (hardware H.264 over RTP/UDP). Off until enabled."""

    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool = False


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["native", "mock"] = "native"
    interval_seconds: float = Field(default=1.0, ge=0.2, le=60.0)
    stale_after_seconds: float = Field(default=5.0, ge=1.0, le=300.0)
    history_size: int = Field(default=60, ge=1, le=600)
    allowed_hosts: list[str] = ["localhost", "127.0.0.1"]
    allowed_origins: list[str] = ["http://localhost:8088", "http://127.0.0.1:8088"]
    ros2_enabled: bool = False
    ros2_interval_seconds: float = Field(default=10.0, ge=5.0, le=300.0)
    ros2_probe_timeout_seconds: float = Field(default=8.0, ge=2.0, le=30.0)
    bpu_temperature_timeout_seconds: float = Field(default=1.0, ge=0.1, le=3.0)
    bpu_temperature_interval_seconds: float = Field(default=30.0, ge=10.0, le=300.0)
    bpu_temperature_max_backoff_seconds: float = Field(default=300.0, ge=30.0, le=1800.0)
    bpu_cpu_proxy_enabled: bool = True
    # Only write path: start/stop the fixed user unit rdk-camera.service. Off by default.
    camera_control_enabled: bool = False
    storage_paths: list[str] = ["/"]
    auth: AuthSettings = AuthSettings()
    vehicle: VehicleSettings = VehicleSettings()
    video: VideoSettings = VideoSettings()
    # Writable state (vehicle.json, generated configs, firmware, password hash).
    # None means ~/.local/state/rdk-platform (the user units use %h/.local/state/rdk-platform;
    # not %S, which is ~/.config for user units on systemd 249 / Ubuntu 22.04).
    state_dir: str | None = None

    @field_validator("state_dir")
    @classmethod
    def state(cls, value):
        return None if value is None else _absolute_path(value)

    @field_validator("allowed_hosts")
    @classmethod
    def hosts(cls, values):
        if not values or len(values) > 16:
            raise ValueError("one to sixteen explicit hosts required")
        for value in values:
            if len(value) > 253 or not re.fullmatch(
                r"[a-zA-Z0-9]+(?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?", value
            ):
                raise ValueError("explicit hostnames or IPv4 addresses only")
        return values

    @field_validator("allowed_origins")
    @classmethod
    def origins(cls, values):
        if not values or len(values) > 16:
            raise ValueError("explicit origins required")
        for value in values:
            u = urlsplit(value)
            if (
                u.scheme not in ("http", "https")
                or not u.hostname
                or u.username
                or u.password
                or u.path
                or u.query
                or u.fragment
            ):
                raise ValueError("origins must be explicit HTTP(S) origins without paths")
            cls.hosts([u.hostname])
            if u.port is not None and not 1 <= u.port <= 65535:
                raise ValueError("invalid port")
        return values

    @field_validator("storage_paths")
    @classmethod
    def paths(cls, values):
        if not values or len(values) > 16:
            raise ValueError("one to sixteen paths required")
        if any(
            not p.startswith("/")
            or ".." in Path(p).parts
            or not re.fullmatch(r"/[a-zA-Z0-9_./-]*", p)
            for p in values
        ):
            raise ValueError("only absolute local storage paths allowed")
        return values

    @model_validator(mode="after")
    def freshness(self):
        if self.stale_after_seconds < self.interval_seconds * 2:
            raise ValueError("stale threshold must be at least twice the interval")
        if self.bpu_temperature_max_backoff_seconds < self.bpu_temperature_interval_seconds:
            raise ValueError("temperature max backoff must cover the normal interval")
        if self.vehicle.enabled and not self.auth.enabled:
            if any(host not in LOCAL_HOSTS for host in self.allowed_hosts):
                raise ValueError("vehicle control on a non-loopback host requires auth.enabled")
        return self

    def resolved_state_dir(self) -> Path:
        if self.state_dir:
            return Path(self.state_dir)
        base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
        return Path(base) / "rdk-platform"


def load_settings(path: str | None = None) -> Settings:
    # JSON is a strict subset of YAML 1.2; no executable YAML tags or extra parser.
    file = Path(path or os.environ.get("RDK_CONFIG", ROOT / "config/default.yaml"))
    return Settings.model_validate(json.loads(file.read_text()))
