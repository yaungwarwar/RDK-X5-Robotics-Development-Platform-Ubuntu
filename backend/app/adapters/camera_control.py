"""Owner-enabled camera power control: start/stop one fixed user-level systemd unit.

Built on the shared :mod:`app.adapters.unit_control` write path. It takes no
parameters from the client: the unit name and argv are constants, no shell is
used, and the backend needs no extra privilege because the unit runs under the
same user's own systemd manager.
"""

import subprocess
import time

from app.adapters.unit_control import (  # noqa: F401  (re-exported for callers/tests)
    STATES,
    SYSTEMCTL,
    ControlError,
    UnitControl,
    user_environment,
)

UNIT = "rdk-camera.service"
ACTIONS = ("start", "stop")


class CameraControlError(ControlError):
    pass


class CameraControl(UnitControl):
    mode = "native"
    error_class = CameraControlError
    label = "Camera"

    def __init__(
        self, enabled, runner=subprocess.run, clock=time.monotonic, uid=None, cooldown=3.0
    ):
        super().__init__(
            UNIT,
            enabled,
            actions=ACTIONS,
            runner=runner,
            clock=clock,
            uid=uid,
            cooldown=cooldown,
            disabled_reason="Camera control is disabled in configuration",
        )

    def check(self, action, current, camera_node_present=None):
        if action == "start" and current["state"] in ("inactive", "failed") and camera_node_present:
            raise CameraControlError(
                "A camera node is already running outside dashboard control; "
                "stop it where it was started first",
                409,
            )

    def act(self, action, camera_node_present=None):
        return super().act(action, camera_node_present=camera_node_present)


class MockCameraControl:
    """Deterministic in-memory double for mock mode and browser tests."""

    mode = "mock"

    def __init__(self, enabled=True):
        self.enabled = enabled
        self.state = "inactive"
        self.last_result = None

    def status(self):
        return {
            "enabled": self.enabled,
            "unit": UNIT,
            "managed": True,
            "state": self.state,
            "sub_state": "running" if self.state == "active" else "dead",
            "pid": 4242 if self.state == "active" else None,
            "reason": None if self.enabled else "Camera control is disabled in configuration",
            "last_action": self.last_result,
        }

    def act(self, action, camera_node_present=None):
        if action not in ACTIONS:
            raise CameraControlError("Unknown camera action", 404)
        if not self.enabled:
            raise CameraControlError("Camera control is disabled in configuration", 403)
        self.state = "active" if action == "start" else "inactive"
        self.last_result = {"action": action, "requested_at": time.time()}
        return self.status()
