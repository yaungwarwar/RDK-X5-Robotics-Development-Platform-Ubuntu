"""Dashboard MAVLink client: vehicle summary and a BlueOS-style MAVLink Inspector (v0.3.0).

One daemon thread listens on the router's loopback dashboard endpoint. State is
bounded: at most ``MAX_TYPES`` message types per (system, component) pair are
kept, each with its latest decoded fields and a smoothed rate. This module only
reads, except one REQUEST_DATA_STREAM while position telemetry is missing, and
the parameter/command messages queued by ``VehicleLinkMixin`` (sent from the
reader thread, since a pymavlink connection is not thread-safe).
"""

import math
import queue
import threading
import time
from datetime import datetime, timezone

from app.adapters.parameters import (
    ParameterError,
    ParameterStore,
    StatusLog,
    VehicleLinkMixin,
    clean_name,
)
from app.models.telemetry import metric

MAX_TYPES = 256
MAX_SOURCES = 16
MAX_FIELD_TEXT = 200
RATE_ALPHA = 0.2
INVALID_AUTOPILOT = 8  # MAV_AUTOPILOT_INVALID: GCS/companion heartbeats
STREAM_RATE_HZ = 4
STREAM_RETRY_SECONDS = 5.0
MISSING_PARAM_GAP = 2.0  # seconds of silence before re-requesting missing parameters
MISSING_PARAM_BATCH = 40


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def clean_fields(fields: dict) -> dict:
    out = {}
    for key, value in fields.items():
        if key == "mavpackettype":
            continue
        if isinstance(value, (bytes, bytearray)):
            value = value.hex()
        if isinstance(value, float) and not math.isfinite(value):
            value = None
        if isinstance(value, str):
            value = value.rstrip("\x00")[:MAX_FIELD_TEXT]
        if isinstance(value, list):
            value = [
                None if isinstance(x, float) and not math.isfinite(x) else x for x in value[:64]
            ]
        out[key] = value
    return out


class MessageStats:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.lock = threading.Lock()
        self.messages: dict[tuple, dict] = {}
        self.sources: set[tuple] = set()
        self.autopilot = None  # (sysid, compid) of the first autopilot heartbeat source
        self.received = 0

    def record(self, name, sysid, compid, fields, autopilot_kind=None):
        now = self.clock()
        with self.lock:
            source = (sysid, compid)
            if source not in self.sources:
                if len(self.sources) >= MAX_SOURCES:
                    return
                self.sources.add(source)
            key = (sysid, compid, name)
            entry = self.messages.get(key)
            if entry is None:
                if sum(1 for k in self.messages if k[:2] == source) >= MAX_TYPES:
                    return
                entry = self.messages[key] = {"count": 0, "first": now, "last": now, "rate": None}
            else:
                dt = now - entry["last"]
                if dt > 0:
                    inst = 1.0 / dt
                    entry["rate"] = (
                        inst
                        if entry["rate"] is None
                        else (1 - RATE_ALPHA) * entry["rate"] + RATE_ALPHA * inst
                    )
            entry["count"] += 1
            entry["last"] = now
            entry["fields"] = fields
            self.received += 1
            if (
                name == "HEARTBEAT"
                and autopilot_kind is not None
                and autopilot_kind != INVALID_AUTOPILOT
            ):
                # Follow the most recent autopilot (board changes may change the system id).
                self.autopilot = source

    def latest(self, name, source=None):
        source = source or self.autopilot
        if source is None:
            return None, None
        with self.lock:
            entry = self.messages.get((*source, name))
            return (dict(entry["fields"]), entry["last"]) if entry else (None, None)

    def inspector(self):
        now = self.clock()
        with self.lock:
            rows = []
            for (sysid, compid, name), entry in sorted(self.messages.items()):
                age = now - entry["last"]
                rate = entry["rate"]
                # A silent stream decays to 0 Hz instead of showing its last rate forever.
                if rate is not None and age > 3.0 / max(rate, 0.01):
                    rate = 0.0
                rows.append(
                    {
                        "name": name,
                        "system_id": sysid,
                        "component_id": compid,
                        "count": entry["count"],
                        "rate_hz": None if rate is None else round(rate, 2),
                        "age_seconds": round(age, 3),
                        "fields": entry["fields"],
                    }
                )
            return {"received": self.received, "messages": rows}


def mode_name(mavutil, fields):
    try:

        class Msg:
            def __init__(self, f):
                self.__dict__.update(f)

            def get_type(self):
                return "HEARTBEAT"

        return mavutil.mode_string_v10(Msg(fields))
    except Exception:
        return None


def summarize(stats: MessageStats, stale_after, enums=None, mode_fn=None, clock=time.time):
    """Vehicle section in the dashboard's measurement format (value/status/source/timestamp)."""
    now = clock()
    hb, hb_at = stats.latest("HEARTBEAT")

    def m(value, unit, source, at, reason=None):
        result = metric(value, unit, source, reason if value is None else None)
        if at is not None:
            result["timestamp"] = _iso(at)
        return result

    connected = hb is not None and now - hb_at <= stale_after
    reason = "No autopilot heartbeat received" if hb is None else None
    sysid = stats.autopilot[0] if stats.autopilot else None
    out = {
        "connected": metric(connected, "bool", "MAVLink HEARTBEAT"),
        "system_id": m(sysid, "id", "MAVLink HEARTBEAT", hb_at, reason),
        "heartbeat_age": metric(
            None if hb is None else round(now - hb_at, 3), "s", "MAVLink HEARTBEAT", reason
        ),
        "messages_received": metric(stats.received, "count", "dashboard MAVLink endpoint"),
    }
    if hb:
        armed = bool(hb.get("base_mode", 0) & 128)
        out["armed"] = m(armed, "bool", "HEARTBEAT.base_mode", hb_at)
        out["mode"] = m(
            mode_fn(hb) if mode_fn else None,
            "mode",
            "HEARTBEAT.custom_mode",
            hb_at,
            "Mode name unavailable",
        )
        out["vehicle_type"] = m(
            _enum(enums, "MAV_TYPE", hb.get("type")), "type", "HEARTBEAT.type", hb_at
        )
        out["autopilot"] = m(
            _enum(enums, "MAV_AUTOPILOT", hb.get("autopilot")), "type", "HEARTBEAT.autopilot", hb_at
        )
        out["system_status"] = m(
            _enum(enums, "MAV_STATE", hb.get("system_status")),
            "state",
            "HEARTBEAT.system_status",
            hb_at,
        )
    else:
        for key in ("armed", "mode", "vehicle_type", "autopilot", "system_status"):
            out[key] = metric(None, "state", "MAVLink HEARTBEAT", reason)

    gps, gps_at = stats.latest("GPS_RAW_INT")
    out["gps_fix"] = m(
        _enum(enums, "GPS_FIX_TYPE", gps.get("fix_type")) if gps else None,
        "fix",
        "GPS_RAW_INT.fix_type",
        gps_at,
        "No GPS_RAW_INT",
    )
    out["satellites"] = m(
        gps.get("satellites_visible") if gps else None,
        "count",
        "GPS_RAW_INT",
        gps_at,
        "No GPS_RAW_INT",
    )

    pos, pos_at = stats.latest("GLOBAL_POSITION_INT")
    out["latitude"] = m(
        pos["lat"] / 1e7 if pos else None, "deg", "GLOBAL_POSITION_INT.lat", pos_at, "No position"
    )
    out["longitude"] = m(
        pos["lon"] / 1e7 if pos else None, "deg", "GLOBAL_POSITION_INT.lon", pos_at, "No position"
    )
    out["relative_altitude"] = m(
        round(pos["relative_alt"] / 1000, 2) if pos else None,
        "m",
        "GLOBAL_POSITION_INT.relative_alt",
        pos_at,
        "No position",
    )
    out["heading"] = m(
        pos["hdg"] / 100 if pos and pos.get("hdg", 65535) != 65535 else None,
        "deg",
        "GLOBAL_POSITION_INT.hdg",
        pos_at,
        "No heading",
    )

    sys_status, sys_at = stats.latest("SYS_STATUS")
    volts = sys_status.get("voltage_battery") if sys_status else None
    out["battery_voltage"] = m(
        None if volts in (None, 65535) else round(volts / 1000, 2),
        "V",
        "SYS_STATUS.voltage_battery",
        sys_at,
        "No SYS_STATUS",
    )
    remaining = sys_status.get("battery_remaining") if sys_status else None
    out["battery_remaining"] = m(
        None if remaining in (None, -1) else remaining,
        "%",
        "SYS_STATUS.battery_remaining",
        sys_at,
        "No SYS_STATUS",
    )

    ekf, ekf_at = stats.latest("EKF_STATUS_REPORT")
    out["ekf_flags"] = m(
        ekf.get("flags") if ekf else None,
        "bitmask",
        "EKF_STATUS_REPORT.flags",
        ekf_at,
        "No EKF_STATUS_REPORT",
    )
    return out


def _enum(enums, name, value):
    if value is None:
        return None
    try:
        entry = enums[name][value]
        return entry.name
    except (KeyError, TypeError):
        return str(value)


class MavlinkClient(VehicleLinkMixin):
    mode = "native"

    def __init__(self, port, stale_after=5.0, enabled=True, connect=None, clock=time.time):
        self.port, self.stale_after, self.enabled = port, stale_after, enabled
        self.stats = MessageStats(clock)
        self.clock = clock
        self._connect = connect
        self.stop_event = threading.Event()
        self.thread = None
        self.error = None
        self.mavutil = None
        self.last_stream_request = float("-inf")
        self.params = ParameterStore(clock)
        self.status = StatusLog(clock)
        self.outbox = queue.Queue(maxsize=256)
        self.last_missing_request = float("-inf")

    def start(self):
        if not self.enabled or self.thread:
            return
        self.thread = threading.Thread(target=self._run, daemon=True, name="rdk-mavlink")
        self.thread.start()

    def _run(self):
        try:
            from pymavlink import mavutil

            self.mavutil = mavutil
            connect = self._connect or mavutil.mavlink_connection
            conn = connect(f"udpin:127.0.0.1:{self.port}", source_system=254, source_component=191)
        except Exception as error:  # missing pymavlink or port in use
            self.error = f"MAVLink endpoint unavailable: {type(error).__name__}"
            return
        try:
            while not self.stop_event.is_set():
                try:
                    msg = conn.recv_match(blocking=True, timeout=0.5)
                except OSError:
                    time.sleep(0.5)
                    continue
                self._drain_outbox(conn)
                self._request_missing_params(conn)
                if msg is None or msg.get_type() == "BAD_DATA":
                    continue
                self._handle(msg)
                fields = clean_fields(msg.to_dict())
                self.stats.record(
                    msg.get_type(),
                    msg.get_srcSystem(),
                    msg.get_srcComponent(),
                    fields,
                    fields.get("autopilot") if msg.get_type() == "HEARTBEAT" else None,
                )
                self._request_streams(conn)
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def _handle(self, msg):
        kind = msg.get_type()
        source = (msg.get_srcSystem(), msg.get_srcComponent())
        if kind == "PARAM_VALUE" and source == self.stats.autopilot:
            self.params.update(
                msg.param_id,
                msg.param_value,
                msg.param_type,
                msg.param_count,
                msg.param_index,
                source,
            )
        elif kind == "STATUSTEXT":
            self.status.add(clean_name(msg.text), int(msg.severity))
        elif kind == "COMMAND_ACK" and msg.get_srcSystem() == (self.stats.autopilot or (None,))[0]:
            result = "accepted" if msg.result == 0 else f"result {msg.result}"
            if self.mavutil:
                entry = self.mavutil.mavlink.enums.get("MAV_RESULT", {}).get(msg.result)
                result = entry.name.replace("MAV_RESULT_", "").lower() if entry else result
            self.status.add(f"Command {msg.command}: {result}", 6 if msg.result == 0 else 4, "ack")

    def _drain_outbox(self, conn):
        while True:
            try:
                send = self.outbox.get_nowait()
            except queue.Empty:
                return
            try:
                send(conn)
            except (OSError, AttributeError, ValueError):
                pass

    def _post(self, send):
        if self.thread is None or not self.thread.is_alive():
            raise ParameterError(503, self.error or "MAVLink client is not running")
        try:
            self.outbox.put_nowait(send)
        except queue.Full:
            raise ParameterError(503, "MAVLink send queue is full; try again") from None

    def _send_param_list(self, source):
        self._post(lambda conn: conn.mav.param_request_list_send(*source))

    def _send_param_set(self, source, name, value, ptype):
        self._post(lambda conn: conn.mav.param_set_send(*source, name.encode(), value, ptype))

    def _send_command(self, source, cmd, args):
        self._post(lambda conn: conn.mav.command_long_send(*source, cmd, 0, *args))

    def _request_missing_params(self, conn):
        """UDP drops some of the ~1300 PARAM_VALUEs; ask for missing indices after a quiet gap."""
        snap_count = self.params.count
        source = self.stats.autopilot
        now = self.clock()
        if (
            source is None
            or snap_count is None
            or len(self.params.params) >= snap_count
            or self.params.updated_at is None
            or now - self.params.updated_at < MISSING_PARAM_GAP
            or now - self.last_missing_request < MISSING_PARAM_GAP
        ):
            return
        with self.params.cond:
            have = {e["index"] for e in self.params.params.values() if e.get("index") is not None}
        missing = [i for i in range(snap_count) if i not in have][:MISSING_PARAM_BATCH]
        if not missing:
            return
        self.last_missing_request = now
        for index in missing:
            try:
                conn.mav.param_request_read_send(*source, b"", index)
            except (OSError, AttributeError):
                return

    def _request_streams(self, conn):
        """ArduPilot streams position/GPS/battery only after a GCS asks (as Mission Planner and
        BlueOS do). Ask at STREAM_RATE_HZ while those messages are missing, at most every
        STREAM_RETRY_SECONDS; this is the only message the client sends."""
        source = self.stats.autopilot
        now = self.clock()
        if source is None or now - self.last_stream_request < STREAM_RETRY_SECONDS:
            return
        _, at = self.stats.latest("GLOBAL_POSITION_INT")
        if at is not None and now - at < STREAM_RETRY_SECONDS:
            return
        self.last_stream_request = now
        try:
            conn.mav.request_data_stream_send(source[0], source[1], 0, STREAM_RATE_HZ, 1)
        except (OSError, AttributeError):
            pass

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)

    def summary(self):
        if not self.enabled:
            reason = "Vehicle support is disabled in configuration"
            return {"connected": metric(None, "bool", "MAVLink", reason)}
        enums = None
        mode_fn = None
        if self.mavutil:
            enums = self.mavutil.mavlink.enums
            mode_fn = lambda hb: mode_name(self.mavutil, hb)  # noqa: E731
        result = summarize(self.stats, self.stale_after, enums, mode_fn, self.clock)
        if self.error:
            result["connected"] = metric(None, "bool", "MAVLink", self.error, status="error")
        return result

    def inspector(self):
        return self.stats.inspector() | {"enabled": self.enabled, "error": self.error}
