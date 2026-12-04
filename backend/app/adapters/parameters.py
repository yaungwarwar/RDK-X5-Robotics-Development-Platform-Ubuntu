"""Autopilot parameters, vehicle commands and status text (BlueOS "Autopilot Parameters" and
"Vehicle Setup").

``ParameterStore`` and ``StatusLog`` are fed by the MAVLink reader thread (or the mock) and read
by the API. Commands are described by ``COMMANDS`` so native and mock behave identically.
"""

import collections
import math
import re
import threading
import time

MAX_PARAMS = 2048  # ArduPilot copter has ~1300
NAME = re.compile(r"^[A-Z0-9_]{1,16}$")
INT_TYPES = {1, 2, 3, 4, 5, 6, 7, 8}  # MAV_PARAM_TYPE_UINT8 .. INT64
SET_TIMEOUT = 3.0

# MAV_CMD ids
CMD_PREFLIGHT_CALIBRATION = 241
CMD_PREFLIGHT_REBOOT_SHUTDOWN = 246
CMD_DO_START_MAG_CAL = 42424
CMD_DO_ACCEPT_MAG_CAL = 42425
CMD_DO_CANCEL_MAG_CAL = 42426

# kind -> (MAV_CMD, params 1..7, description). Every command requires a disarmed vehicle.
COMMANDS = {
    "reboot": (CMD_PREFLIGHT_REBOOT_SHUTDOWN, (1, 0, 0, 0, 0, 0, 0), "Reboot autopilot"),
    "calibrate-gyro": (CMD_PREFLIGHT_CALIBRATION, (1, 0, 0, 0, 0, 0, 0), "Gyroscope calibration"),
    "calibrate-baro": (CMD_PREFLIGHT_CALIBRATION, (0, 0, 1, 0, 0, 0, 0), "Barometer calibration"),
    "calibrate-level": (CMD_PREFLIGHT_CALIBRATION, (0, 0, 0, 0, 2, 0, 0), "Board level"),
    "calibrate-accel-simple": (
        CMD_PREFLIGHT_CALIBRATION,
        (0, 0, 0, 0, 4, 0, 0),
        "Simple accelerometer calibration",
    ),
    # bitmask 0 = all compasses, retry 0, autosave 1, delay 0, autoreboot 0
    "calibrate-compass": (CMD_DO_START_MAG_CAL, (0, 0, 1, 0, 0, 0, 0), "Compass calibration"),
    "accept-compass": (CMD_DO_ACCEPT_MAG_CAL, (0, 0, 0, 0, 0, 0, 0), "Accept compass calibration"),
    "cancel-compass": (CMD_DO_CANCEL_MAG_CAL, (0, 0, 0, 0, 0, 0, 0), "Cancel compass calibration"),
}


class ParameterError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def clean_name(raw) -> str:
    if isinstance(raw, bytes):
        raw = raw.decode("ascii", "replace")
    return str(raw).split("\x00", 1)[0].strip()


def display_value(value, ptype):
    if value is None or not math.isfinite(value):
        return None
    return int(round(value)) if ptype in INT_TYPES else value


class ParameterStore:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.cond = threading.Condition()
        self.params: dict[str, dict] = {}
        self.count = None
        self.requested_at = None
        self.updated_at = None
        self.source = None

    def reset(self):
        with self.cond:
            self.params.clear()
            self.count = None
            self.updated_at = None

    def mark_requested(self):
        with self.cond:
            self.requested_at = self.clock()

    def update(self, name, value, ptype, count=None, index=None, source=None):
        name = clean_name(name)
        if not NAME.match(name):
            return
        with self.cond:
            if source is not None and self.source not in (None, source):
                # A different autopilot (board change): start over.
                self.params.clear()
                self.count = None
            self.source = source if source is not None else self.source
            if name not in self.params and len(self.params) >= MAX_PARAMS:
                return
            entry = self.params.setdefault(name, {"seq": 0})
            entry.update(
                value=display_value(float(value), int(ptype)), type=int(ptype), at=self.clock()
            )
            # Echoes of PARAM_SET carry index 65535; keep the real index from the list.
            if index is not None and 0 <= index < MAX_PARAMS:
                entry["index"] = int(index)
            entry["seq"] += 1
            if count is not None and 0 < count <= MAX_PARAMS:
                self.count = int(count)
            self.updated_at = self.clock()
            self.cond.notify_all()

    def get(self, name):
        with self.cond:
            entry = self.params.get(name)
            return dict(entry) if entry else None

    def wait_for(self, name, after_seq, timeout=SET_TIMEOUT):
        """Block until NAME has a PARAM_VALUE newer than AFTER_SEQ; return the entry or None."""
        deadline = self.clock() + timeout
        with self.cond:
            while True:
                entry = self.params.get(name)
                if entry and entry["seq"] > after_seq:
                    return dict(entry)
                remaining = deadline - self.clock()
                if remaining <= 0:
                    return None
                self.cond.wait(min(remaining, 0.25))

    def snapshot(self):
        with self.cond:
            received = len(self.params)
            return {
                "count": self.count,
                "received": received,
                "complete": self.count is not None and received >= self.count,
                "loading": self.requested_at is not None
                and (self.count is None or received < self.count)
                and self.clock() - self.requested_at < 60,
                "updated_at": self.updated_at,
                "parameters": [
                    {"name": name, "value": e["value"], "type": e["type"]}
                    for name, e in sorted(self.params.items())
                ],
            }


SEVERITY = ["emergency", "alert", "critical", "error", "warning", "notice", "info", "debug"]


class StatusLog:
    """Recent STATUSTEXT and COMMAND_ACK lines, newest last (BlueOS shows these as notifications)."""

    def __init__(self, clock=time.time, size=100):
        self.clock = clock
        self.lines = collections.deque(maxlen=size)
        self.lock = threading.Lock()
        self.seq = 0

    def add(self, text, severity=6, source="autopilot"):
        text = clean_name(text) if isinstance(text, bytes) else str(text).split("\x00", 1)[0]
        with self.lock:
            self.seq += 1
            self.lines.append(
                {
                    "seq": self.seq,
                    "time": self.clock(),
                    "severity": SEVERITY[severity] if 0 <= severity < 8 else "info",
                    "text": text[:200],
                    "source": source,
                }
            )

    def recent(self, after=0):
        with self.lock:
            return [dict(line) for line in self.lines if line["seq"] > after]


def validate_set(name, value):
    if not NAME.match(name or ""):
        raise ParameterError(422, "Parameter names are 1-16 characters A-Z, 0-9 and _")
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise ParameterError(422, "Parameter value must be a finite number")


class VehicleLinkMixin:
    """Parameter and command API shared by the native client and the mock.

    Subclasses provide ``stats`` (MessageStats), ``params``, ``status``, ``clock`` and the
    transport hooks ``_send_param_list``, ``_send_param_set`` and ``_send_command``.
    """

    heartbeat_timeout = 5.0

    def _autopilot(self):
        source = self.stats.autopilot
        hb, at = self.stats.latest("HEARTBEAT")
        if source is None or hb is None or self.clock() - at > self.heartbeat_timeout:
            raise ParameterError(409, "No autopilot heartbeat; start the autopilot first")
        return source, hb

    def _require_disarmed(self):
        _, hb = self._autopilot()
        if hb.get("base_mode", 0) & 128:
            raise ParameterError(409, "Refused while the vehicle is armed; disarm first")

    def parameters(self):
        return self.params.snapshot()

    def refresh_parameters(self):
        source, _ = self._autopilot()
        self.params.reset()
        self.params.mark_requested()
        self._send_param_list(source)
        return self.params.snapshot()

    def set_parameter(self, name, value):
        validate_set(name, value)
        source, _ = self._autopilot()
        entry = self.params.get(name)
        if entry is None:
            raise ParameterError(404, f"Unknown parameter {name}; load the parameter list first")
        self._send_param_set(source, name, float(value), entry["type"])
        echoed = self.params.wait_for(name, entry["seq"], SET_TIMEOUT)
        if echoed is None:
            # One retry: PARAM_SET and its PARAM_VALUE echo travel over UDP.
            self._send_param_set(source, name, float(value), entry["type"])
            echoed = self.params.wait_for(name, entry["seq"], SET_TIMEOUT)
        if echoed is None:
            raise ParameterError(504, f"The autopilot did not confirm {name}")
        accepted = echoed["value"] is not None and math.isclose(
            float(echoed["value"]), float(value), rel_tol=1e-5, abs_tol=1e-6
        )
        return {"name": name, "value": echoed["value"], "accepted": accepted}

    def command(self, kind):
        if kind not in COMMANDS:
            raise ParameterError(404, "Unknown vehicle command")
        self._require_disarmed()
        source, _ = self._autopilot()
        cmd, args, label = COMMANDS[kind]
        self._send_command(source, cmd, args)
        self.status.add(f"{label}: sent", 6, "dashboard")
        return {"kind": kind, "sent": True}

    def statustext(self, after=0):
        return {"lines": self.status.recent(after)}
