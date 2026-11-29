#!/usr/bin/python3
"""RDK X5 video streamer (BlueOS-style "Video Streams" worker).

Runs under the system Python (it needs D-Robotics ``hobot_vio``) as the user unit
``rdk-video.service``. For each configured stream:

    MIPI camera --(hardware scaler, zero-copy bind)--> hardware H.264 encoder
        --> ffmpeg (stream copy, no re-encode) --> RTP/UDP to each destination

QGroundControl and Mission Planner receive RTP H.264 on UDP 5600 by default, the
same as a BlueOS UDP stream. The config file is written by the dashboard backend;
this process only reads it, and writes a status file next to it every second.

    video_stream.py <config.json>
"""

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

FFMPEG = "/usr/bin/ffmpeg"
H264 = 1  # libsrcampy encode type
STATUS_NAME = "video-status.json"
RETRY_SECONDS = 5.0


def log(*parts):
    print(*parts, file=sys.stderr, flush=True)


class Stream(threading.Thread):
    def __init__(self, config, stop, channel):
        super().__init__(daemon=True, name=f"stream-{config['id']}")
        self.config, self.stop, self.channel = config, stop, channel
        self.state = "starting"
        self.error = None
        self.frames = 0
        self.fps = 0.0
        self.kbps = 0.0
        self.started = None

    def snapshot(self):
        return {
            "state": self.state,
            "error": self.error,
            "frames": self.frames,
            "fps": round(self.fps, 1),
            "kbps": round(self.kbps),
            "started": self.started,
        }

    def ffmpeg(self):
        c = self.config
        argv = [FFMPEG, "-hide_banner", "-loglevel", "error", "-fflags", "+genpts"]
        argv += ["-f", "h264", "-framerate", str(c["fps"]), "-i", "pipe:0"]
        for dest in c["destinations"]:
            host, port = dest.rsplit(":", 1)
            argv += ["-map", "0:v", "-c", "copy", "-f", "rtp", "-payload_type", "96"]
            argv += [f"rtp://{host}:{int(port)}?pkt_size=1200"]
        return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)

    def run(self):
        while not self.stop.is_set():
            try:
                self.stream_once()
            except Exception as error:  # camera busy, encoder failure, ffmpeg missing
                self.state, self.error = "error", f"{type(error).__name__}: {error}"[:200]
                log(f"[{self.config['id']}] {self.error}")
            if not self.stop.wait(RETRY_SECONDS):
                self.state = "starting"
        self.state = "stopped"

    def stream_once(self):
        from hobot_vio import libsrcampy as srcampy

        c = self.config
        cam = srcampy.Camera()
        if cam.open_cam(c["camera"], -1, c["fps"], [c["width"]], [c["height"]]) != 0:
            raise RuntimeError(
                f"camera {c['camera']} could not open {c['width']}x{c['height']} "
                "(in use, or size not supported)"
            )
        enc = srcampy.Encoder()
        ff = None
        try:
            if enc.encode(self.channel, H264, c["width"], c["height"], c["bitrate_kbps"]) != 0:
                raise RuntimeError("hardware encoder rejected the settings")
            if srcampy.bind(cam, enc) != 0:
                raise RuntimeError("could not bind camera to encoder")
            ff = self.ffmpeg()
            self.state, self.error, self.started = "streaming", None, time.time()
            window_start, window_frames, window_bytes = time.time(), 0, 0
            while not self.stop.is_set():
                frame = enc.get_img()
                if not frame:
                    continue
                try:
                    ff.stdin.write(frame)
                except (BrokenPipeError, OSError):
                    raise RuntimeError("ffmpeg exited") from None
                self.frames += 1
                window_frames += 1
                window_bytes += len(frame)
                elapsed = time.time() - window_start
                if elapsed >= 1.0:
                    self.fps = window_frames / elapsed
                    self.kbps = window_bytes * 8 / elapsed / 1000
                    window_start, window_frames, window_bytes = time.time(), 0, 0
        finally:
            self.fps = self.kbps = 0.0
            if ff is not None:
                try:
                    ff.stdin.close()
                except OSError:
                    pass
                try:
                    ff.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    ff.kill()
            try:
                srcampy.unbind(cam, enc)
            except Exception:
                pass
            enc.close()
            cam.close_cam()


def write_status(path, streams, error=None):
    data = {
        "pid": os.getpid(),
        "updated": time.time(),
        "error": error,
        "streams": {s.config["id"]: s.snapshot() for s in streams},
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def main(argv):
    if len(argv) != 2:
        log("usage: video_stream.py <config.json>")
        return 2
    config_path = Path(argv[1])
    status_path = config_path.with_name(STATUS_NAME)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    try:
        config = json.loads(config_path.read_text())
        enabled = [s for s in config.get("streams", []) if s.get("enabled", True)]
    except (OSError, ValueError) as error:
        write_status(status_path, [], f"Cannot read {config_path.name}: {error}")
        return 1
    if not enabled:
        write_status(status_path, [], "No enabled streams")
        return 0
    streams = [Stream(c, stop, channel) for channel, c in enumerate(enabled)]
    for s in streams:
        s.start()
    while not stop.wait(1.0):
        write_status(status_path, streams)
    for s in streams:
        s.join(timeout=5)
    write_status(status_path, streams)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
