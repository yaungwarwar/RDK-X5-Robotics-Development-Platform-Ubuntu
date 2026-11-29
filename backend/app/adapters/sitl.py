"""BlueOS-style built-in SITL: firmware install and launch configuration (v0.3.0).

Firmware comes only from the fixed ArduPilot firmware server over HTTPS. The
matching default parameter files come from the ArduPilot GitHub repository at
the exact commit recorded in the firmware's ``git-version.txt``, using the same
frame → parameter-file mapping as ``Tools/autotest/pysim/vehicleinfo.json``.

There is no aarch64 SITL build on the firmware server. On the RDK X5 (and on
BlueOS for Raspberry Pi 5) the statically linked ``SITL_arm_linux_gnueabihf``
build runs through the kernel's 32-bit compatibility mode.
"""

import hashlib
import platform
import re
import shutil
import threading
import time
import urllib.request
from pathlib import Path

FIRMWARE_HOST = "https://firmware.ardupilot.org"
PARAMS_HOST = "https://raw.githubusercontent.com/ArduPilot/ardupilot"
MAX_BINARY = 64 * 1024 * 1024
MAX_TEXT = 256 * 1024
TIMEOUT = 30

VEHICLES = {
    "copter": {"path": "Copter", "binary": "arducopter"},
    "plane": {"path": "Plane", "binary": "arduplane"},
    "rover": {"path": "Rover", "binary": "ardurover"},
}
# Dashboard label → firmware-server directory.
CHANNELS = {"stable": "stable", "beta": "beta", "dev": "latest"}
# vehicleinfo.json equivalents: (SITL --model, default parameter files under Tools/autotest).
FRAMES = {
    "copter": {
        "quad-x": ("X", ["default_params/copter.parm", "default_params/copter-X.parm"]),
        "quad-plus": ("+", ["default_params/copter.parm"]),
        "hexa-x": (
            "hexax",
            [
                "default_params/copter.parm",
                "default_params/copter-hexa.parm",
                "default_params/copter-X.parm",
            ],
        ),
        "hexa-plus": ("hexa", ["default_params/copter.parm", "default_params/copter-hexa.parm"]),
        "octa-plus": ("octa", ["default_params/copter.parm", "default_params/copter-octa.parm"]),
    },
    "plane": {"plane": ("plane", ["models/plane.parm"])},
    "rover": {"rover": ("rover", ["default_params/rover.parm"])},
}
DEFAULT_FRAME = {"copter": "quad-x", "plane": "plane", "rover": "rover"}
PLATFORMS = {
    "x86_64": ("SITL_x86_64_linux_gnu", 62),  # ELF e_machine EM_X86_64
    "aarch64": ("SITL_arm_linux_gnueabihf", 40),  # EM_ARM via AArch32 compat
    "armv7l": ("SITL_arm_linux_gnueabihf", 40),
}


class SitlError(RuntimeError):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def host_platform(machine=None):
    machine = machine or platform.machine()
    if machine not in PLATFORMS:
        raise SitlError(f"No SITL build for {machine}", 501)
    return PLATFORMS[machine]


def firmware_url(vehicle, channel, platform_dir, name):
    return f"{FIRMWARE_HOST}/{VEHICLES[vehicle]['path']}/{CHANNELS[channel]}/{platform_dir}/{name}"


def parse_git_version(text):
    commit = re.search(r"^commit ([0-9a-f]{40})$", text, re.M)
    version = re.search(r"^APMVERSION: (.+)$", text, re.M)
    if not commit:
        raise SitlError("Firmware git-version.txt has no commit", 502)
    return commit.group(1), version.group(1).strip() if version else None


def check_elf(path: Path, machine: int):
    with path.open("rb") as handle:
        header = handle.read(20)
    if len(header) < 20 or header[:4] != b"\x7fELF":
        raise SitlError("Downloaded firmware is not an ELF executable", 502)
    little = header[5] == 1
    found = int.from_bytes(header[18:20], "little" if little else "big")
    if found != machine:
        raise SitlError("Downloaded firmware is for a different CPU architecture", 502)


def fetch(url, target: Path | None, limit, opener=urllib.request.urlopen):
    """Download one HTTPS URL with a size cap; return bytes or write to target."""
    if not url.startswith("https://"):
        raise SitlError("Only HTTPS downloads are allowed", 500)
    request = urllib.request.Request(url, headers={"User-Agent": "rdk-control-center"})
    try:
        with opener(request, timeout=TIMEOUT) as response:
            if getattr(response, "status", 200) != 200:
                raise SitlError(f"Download failed ({response.status})", 502)
            total, chunks = 0, []
            sink = target.open("wb") if target else None
            try:
                while chunk := response.read(256 * 1024):
                    total += len(chunk)
                    if total > limit:
                        raise SitlError("Download exceeds the size limit", 502)
                    if sink:
                        sink.write(chunk)
                    else:
                        chunks.append(chunk)
            finally:
                if sink:
                    sink.close()
    except SitlError:
        raise
    except OSError as error:
        raise SitlError("Firmware download failed; check the internet connection", 502) from error
    return None if target else b"".join(chunks)


def launch_environment(vehicle, frame, home, base_port, state_root: Path):
    model, files = FRAMES[vehicle][frame]
    defaults = ",".join(str(state_root / "sitl/params" / Path(f).name) for f in files)
    home_text = ",".join(f"{v:.7f}".rstrip("0").rstrip(".") for v in home)
    return {
        "SITL_MODEL": model,
        "SITL_HOME": home_text,
        "SITL_DEFAULTS": defaults,
        "SITL_BASE_PORT": str(base_port),
    }


class SitlInstaller:
    """Downloads one firmware at a time in a background thread."""

    def __init__(self, state, opener=urllib.request.urlopen, machine=None, clock=time.time):
        self.state = state
        self.opener = opener
        self.machine = machine
        self.clock = clock
        self.lock = threading.Lock()
        self.thread = None
        self.progress = {"state": "idle", "message": None, "started_at": None}

    def installed(self):
        return self.state.read_json("sitl/firmware.json")

    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, vehicle, channel, background=True):
        if vehicle not in VEHICLES or channel not in CHANNELS:
            raise SitlError("Unknown vehicle or firmware channel", 422)
        host_platform(self.machine)
        with self.lock:
            if self.busy():
                raise SitlError("A firmware installation is already running", 429)
            self.progress = {
                "state": "installing",
                "message": f"Downloading {vehicle} {channel}",
                "started_at": self.clock(),
            }
            if not background:
                self._install(vehicle, channel)
                return self.progress
            self.thread = threading.Thread(
                target=self._install, args=(vehicle, channel), daemon=True, name="rdk-sitl-fw"
            )
            self.thread.start()
        return self.progress

    def _install(self, vehicle, channel):
        try:
            record = self.install(vehicle, channel)
            self.progress = {
                "state": "installed",
                "message": f"Successfully installed new firmware ({record['version']})",
                "started_at": self.progress["started_at"],
            }
        except SitlError as error:
            self.progress = {
                "state": "failed",
                "message": str(error),
                "started_at": self.progress["started_at"],
            }
        except Exception:  # never leave the UI stuck in "installing"
            self.progress = {
                "state": "failed",
                "message": "Firmware installation failed unexpectedly",
                "started_at": self.progress["started_at"],
            }

    def install(self, vehicle, channel):
        platform_dir, elf_machine = host_platform(self.machine)
        binary_name = VEHICLES[vehicle]["binary"]
        sitl = self.state.ensure("sitl")
        staging = self.state.ensure("sitl/.staging")
        for old in staging.iterdir():
            old.unlink()
        info = fetch(
            firmware_url(vehicle, channel, platform_dir, "git-version.txt"),
            None,
            MAX_TEXT,
            self.opener,
        ).decode("utf-8", "replace")
        commit, version = parse_git_version(info)
        binary = staging / "ardupilot"
        fetch(
            firmware_url(vehicle, channel, platform_dir, binary_name),
            binary,
            MAX_BINARY,
            self.opener,
        )
        check_elf(binary, elf_machine)
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
        params = {}
        for frame in FRAMES[vehicle].values():
            for rel in frame[1]:
                if rel in params:
                    continue
                url = f"{PARAMS_HOST}/{commit}/Tools/autotest/{rel}"
                (staging / Path(rel).name).write_bytes(fetch(url, None, MAX_TEXT, self.opener))
                params[rel] = url
        binary.chmod(0o700)
        # Activate: params first, then binary, then the record (the record is the commit point).
        params_dir = self.state.ensure("sitl/params")
        for old in params_dir.iterdir():
            old.unlink()
        for rel in params:
            target = params_dir / Path(rel).name
            shutil.move(str(staging / Path(rel).name), target)
            target.chmod(0o600)
        self.state.ensure("sitl/bin")
        binary.replace(sitl / "bin/ardupilot")
        record = {
            "vehicle": vehicle,
            "channel": channel,
            "platform": platform_dir,
            "version": version,
            "commit": commit,
            "sha256": digest,
            "source": firmware_url(vehicle, channel, platform_dir, binary_name),
            "params": params,
            "installed_at": self.clock(),
        }
        self.state.write_json("sitl/firmware.json", record)
        return record
