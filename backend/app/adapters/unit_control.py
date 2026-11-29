"""Start/stop/restart one fixed user-level systemd unit (shared by all write paths).

The unit name and argv are constants chosen by the backend, never by the
client; no shell is used. The units run under the service user's own systemd
manager, so the backend needs no extra privilege.
"""

import os
import subprocess
import threading
import time

SYSTEMCTL = "/usr/bin/systemctl"
STATES = {"active", "inactive", "activating", "deactivating", "failed", "reloading"}


class ControlError(RuntimeError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def user_environment(uid=None):
    uid = os.getuid() if uid is None else uid
    runtime = f"/run/user/{int(uid)}"
    return {
        "PATH": "/usr/bin:/bin",
        "LANG": "C",
        "SYSTEMD_PAGER": "",
        "XDG_RUNTIME_DIR": runtime,
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus",
    }


class UnitControl:
    error_class = ControlError
    label = "Service"

    def __init__(
        self,
        unit,
        enabled=True,
        actions=("start", "stop", "restart"),
        runner=subprocess.run,
        clock=time.monotonic,
        uid=None,
        cooldown=3.0,
        disabled_reason="Control is disabled in configuration",
    ):
        self.unit, self.actions = unit, tuple(actions)
        self.enabled = bool(enabled)
        self.runner, self.clock, self.cooldown = runner, clock, cooldown
        self.disabled_reason = disabled_reason
        self.env = user_environment(uid)
        self.lock = threading.Lock()
        self.last_action = None
        self.last_result = None

    def _run(self, *args, timeout=5):
        return self.runner(
            [SYSTEMCTL, "--user", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=self.env,
            stdin=subprocess.DEVNULL,
        )

    def status(self):
        result = {
            "enabled": self.enabled,
            "unit": self.unit,
            "managed": False,
            "state": None,
            "sub_state": None,
            "pid": None,
            "reason": None,
            "last_action": self.last_result,
        }
        if not self.enabled:
            result["reason"] = self.disabled_reason
            return result
        try:
            proc = self._run(
                "show", self.unit, "--property=LoadState,ActiveState,SubState,MainPID", "--no-pager"
            )
        except (OSError, subprocess.TimeoutExpired):
            result["reason"] = "User service manager unavailable or timed out"
            return result
        fields = dict(line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line)
        if proc.returncode != 0 or fields.get("ActiveState") not in STATES:
            result["reason"] = "User service manager unavailable"
            return result
        result["managed"] = fields.get("LoadState") == "loaded"
        result["state"] = fields["ActiveState"]
        result["sub_state"] = fields.get("SubState")
        pid = fields.get("MainPID", "0")
        result["pid"] = int(pid) if pid.isdigit() and int(pid) > 0 else None
        if not result["managed"]:
            result["reason"] = f"{self.unit} is not installed for this user"
        return result

    def check(self, action, current, **context):
        """Hook for subclasses to refuse an action given the current status."""

    def act(self, action, rate_limit=True, **context):
        error = self.error_class
        if action not in self.actions:
            raise error(f"Unknown {self.label.lower()} action", 404)
        if not self.enabled:
            raise error(self.disabled_reason, 403)
        if not self.lock.acquire(blocking=False):
            raise error(f"Another {self.label.lower()} action is in progress", 429)
        try:
            now = self.clock()
            if (
                rate_limit
                and self.last_action is not None
                and now - self.last_action < self.cooldown
            ):
                raise error(f"{self.label} action rate limited; retry shortly", 429)
            current = self.status()
            if not current["managed"]:
                raise error(current["reason"] or f"{self.label} service unavailable", 503)
            self.check(action, current, **context)
            self.last_action = now
            try:
                proc = self._run("--no-block", action, self.unit, timeout=10)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise error(f"{self.label} service request failed", 502) from exc
            if proc.returncode != 0:
                raise error(f"{self.label} service request was rejected", 502)
            self.last_result = {"action": action, "requested_at": time.time()}
            return self.status()
        finally:
            self.lock.release()
