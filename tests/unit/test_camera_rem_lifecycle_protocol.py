"""REM-003 stuck-worker quarantine and REM-004 explicit ACK protocol regressions.

Deterministic: termination failure is simulated by withholding the real child's
terminate/kill/wait, never by waiting on wall-clock behaviour of a stuck kernel read.
"""

import asyncio
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "prototype/camera_lab"))
import native_supervisor as supervisor  # noqa: E402
import server as lab  # noqa: E402

FAKE = [sys.executable, str(ROOT / "tests/fixtures/native_camera_fake.py"), "frame"]
ORIGIN = {"origin": "http://localhost:18100"}


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class Withheld:
    """Makes a real child unterminatable from the supervisor's point of view."""

    def __init__(self, process):
        self.process = process
        self.terminate_calls = 0
        self.kill_calls = 0
        process.terminate = self.terminate
        process.kill = self.kill
        process.wait = self.wait

    def terminate(self):
        self.terminate_calls += 1

    def kill(self):
        self.kill_calls += 1

    async def wait(self):
        await asyncio.Event().wait()  # never completes: process "could not be reaped"

    async def release(self):
        for name in ("terminate", "kill", "wait"):
            delattr(self.process, name)
        self.process.kill()  # genuine termination, then genuine reaping
        await self.process.wait()


async def quarantined(monkeypatch):
    monkeypatch.setattr(supervisor, "STOP_TIMEOUT", 0.05)
    active = supervisor.NativeSupervisor(FAKE)
    await active.start("left", "raw", lab.LatestFrame())
    held = Withheld(active.process)
    with pytest.raises(RuntimeError, match="could not be reaped"):
        await active.stop()
    return active, held


def test_failed_termination_quarantines_without_releasing(monkeypatch):
    async def scenario():
        active, held = await quarantined(monkeypatch)
        pid = active.process.pid
        status = active.status()
        assert status["state"] == "cleanup_failed" and status["reserved"]
        assert status["process_held"] and status["process_exited"] is False
        assert not status["accepting_starts"] and status["cleanup_attempts"] == 1
        assert "could not be reaped" in status["reason"]
        assert len(status["reason"]) <= supervisor.REASON_LIMIT
        assert not active.stopped_event.is_set()  # never falsely reported stopped
        assert held.terminate_calls == 1 and held.kill_calls == 1
        assert alive(pid)
        await held.release()

    asyncio.run(scenario())


def test_repeated_stop_requests_share_one_cleanup_then_retry(monkeypatch):
    async def scenario():
        active, held = await quarantined(monkeypatch)
        first, second = active.stop(), active.stop()
        results = await asyncio.gather(first, second, return_exceptions=True)
        assert all(isinstance(r, RuntimeError) for r in results)
        assert active.cleanup_attempts == 2  # both requests shared one new attempt
        assert held.kill_calls == 2
        assert active.reserved and active.state == "cleanup_failed"
        await held.release()

    asyncio.run(scenario())


def test_cancelled_waiter_propagates_while_shared_cleanup_completes(monkeypatch):
    async def scenario():
        active, held = await quarantined(monkeypatch)
        waiter = asyncio.create_task(active.stop())
        await asyncio.sleep(0)  # let the waiter create the shared attempt
        shared = active.cleanup_task
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        await asyncio.wait({shared})
        assert isinstance(shared.exception(), RuntimeError)
        assert active.state == "cleanup_failed" and active.reserved
        await held.release()

    asyncio.run(scenario())


def test_reconnect_fails_clearly_without_spawning_while_quarantined(monkeypatch):
    async def scenario():
        active, held = await quarantined(monkeypatch)
        spawned = []
        original = supervisor.asyncio.create_subprocess_exec

        async def counting(*args, **kwargs):
            spawned.append(args)
            return await original(*args, **kwargs)

        monkeypatch.setattr(supervisor.asyncio, "create_subprocess_exec", counting)
        for _ in range(2):
            with pytest.raises(RuntimeError, match="quarantined until the previous worker"):
                await active.start("left", "raw", lab.LatestFrame())
        assert spawned == [] and active.state == "cleanup_failed"
        await held.release()

    asyncio.run(scenario())


def test_recovery_only_after_verified_termination(monkeypatch):
    async def scenario():
        active, held = await quarantined(monkeypatch)
        old_pid = active.process.pid
        await held.release()  # child genuinely killed and reaped
        assert not alive(old_pid)
        status = active.status()
        # Still not reported idle until the retained cleanup is completed.
        assert status["state"] == "cleanup_failed" and status["process_exited"]
        assert status["accepting_starts"]
        await active.start("left", "raw", lab.LatestFrame())
        assert active.state == "active" and active.process.pid != old_pid
        assert active.cleanup_attempts == 0 and active.cleanup_failure is None
        await active.stop()
        assert active.status()["state"] == "idle" and not active.reserved
        assert active.stopped_event.is_set()

    asyncio.run(scenario())


def test_explicit_stop_after_verified_termination_releases_slot(monkeypatch):
    async def scenario():
        active, held = await quarantined(monkeypatch)
        await held.release()
        await active.stop()
        assert active.process is None and not active.reserved and active.state == "idle"

    asyncio.run(scenario())


def test_bounded_reason_is_printable_short_and_redacted():
    reason = supervisor.bounded_reason("token=abc\x1b[31m\n" + "x" * 1000)
    assert "abc" not in reason and "[redacted]" in reason
    assert reason.isprintable() and len(reason) <= supervisor.REASON_LIMIT


class QuarantinedNative(supervisor.NativeSupervisor):
    """Status-level double: held, unexited handle after a failed cleanup."""

    def __init__(self):
        super().__init__(FAKE)
        self.process = type("Held", (), {"returncode": None, "pid": -1})()
        self.reserved = True
        self.cleanup_attempts = 1
        self.cleanup_failure = "cleanup attempt 1 failed: Native worker could not be reaped"
        self.set_state("cleanup_failed")


def test_lab_status_and_websocket_report_quarantine(monkeypatch):
    monkeypatch.setattr(lab, "native", QuarantinedNative())
    with TestClient(lab.app, base_url="http://localhost:18100") as client:
        worker = client.get("/lab/status").json()["native_worker"]
        assert worker["state"] == "cleanup_failed" and worker["reserved"]
        assert worker["process_held"] and not worker["accepting_starts"]
        assert "could not be reaped" in worker["reason"]
        with client.websocket_connect(
            "ws://localhost:18100/lab/preview/left?source=native", headers=ORIGIN
        ) as ws:
            message = ws.receive_json()
            assert message["type"] == "error" and "quarantined" in message["message"]
        assert not lab.clients
        assert client.get("/lab/status").json()["native_worker"]["state"] == "cleanup_failed"


def test_idle_supervisor_status_is_idle():
    status = supervisor.NativeSupervisor(FAKE).status()
    assert status["state"] == "idle" and status["accepting_starts"]
    assert not status["reserved"] and not status["process_held"]


# ---- REM-004: client message classification ---------------------------------


@pytest.mark.parametrize(
    "message, outstanding, last, expected",
    [
        ({"type": "websocket.receive", "text": "ack:7"}, 7, 6, "ack"),
        ({"type": "websocket.receive", "text": "ack:6"}, 7, 6, "duplicate"),
        ({"type": "websocket.receive", "text": "ack:3"}, 7, 6, "duplicate"),
        ({"type": "websocket.receive", "text": "ack:8"}, 7, 6, "unexpected"),
        ({"type": "websocket.receive", "text": "ack:6"}, None, 6, "duplicate"),
        ({"type": "websocket.receive", "text": "ack:9"}, None, 6, "unexpected"),
        ({"type": "websocket.receive", "text": "ack:1"}, None, 0, "unexpected"),
        ({"type": "websocket.receive", "text": "hello"}, None, 6, "invalid"),
        ({"type": "websocket.receive", "text": "ack:07"}, 7, 6, "invalid"),
        ({"type": "websocket.receive", "text": "ack:7 "}, 7, 6, "invalid"),
        ({"type": "websocket.receive", "text": "ack:" + "9" * 17}, 7, 6, "invalid"),
        ({"type": "websocket.receive", "bytes": b"ack:7"}, 7, 6, "binary"),
        ({"type": "websocket.disconnect", "code": 1000}, 7, 6, "disconnect"),
    ],
)
def test_client_message_classification(message, outstanding, last, expected):
    assert lab.classify_client_message(message, outstanding, last) == expected


def receive_frame(ws):
    meta = ws.receive_json()
    while meta["type"] != "frame":
        meta = ws.receive_json()
    assert ws.receive_bytes()
    return meta


def closed(ws):
    """Return the close event; any further data message is a test failure."""
    with pytest.raises(WebSocketDisconnect) as info:
        message = ws.receive_text()
        pytest.fail(f"unexpected message before close: {message[:200]}")
    return info.value


def expect_rejection(ws, code, close_code):
    error = ws.receive_json()
    assert error["type"] == "error" and error["code"] == code
    assert error["message"] == lab.VIOLATIONS[code]
    disconnect = closed(ws)
    assert disconnect.code == close_code


@pytest.mark.parametrize(
    "send, code, close_code, counter",
    [
        (
            lambda ws, m: ws.send_text(f"ack:{m['sequence'] + 1000}"),
            "unexpected",
            1008,
            "unexpected",
        ),
        (lambda ws, m: ws.send_text("wrong"), "invalid", 1008, "invalid"),
        (lambda ws, m: ws.send_bytes(b"ack:1"), "binary", 1003, "invalid"),
    ],
)
def test_ack_phase_violations_are_explicit(send, code, close_code, counter):
    with TestClient(lab.app, base_url="http://localhost:18100") as client:
        before = client.get("/lab/status").json()["acknowledgements"]
        with client.websocket_connect(
            "ws://localhost:18100/lab/preview/left", headers=ORIGIN
        ) as ws:
            send(ws, receive_frame(ws))
            expect_rejection(ws, code, close_code)
        after = client.get("/lab/status").json()["acknowledgements"]
        assert after[counter] == before[counter] + 1
        assert after["acknowledged"] == before["acknowledged"]
        assert not lab.clients


def test_duplicate_ack_while_next_ack_outstanding_is_rejected():
    with TestClient(lab.app, base_url="http://localhost:18100") as client:
        before = client.get("/lab/status").json()["acknowledgements"]
        with client.websocket_connect(
            "ws://localhost:18100/lab/preview/left", headers=ORIGIN
        ) as ws:
            first = receive_frame(ws)
            ws.send_text(f"ack:{first['sequence']}")
            second = receive_frame(ws)
            assert second["acknowledged_frames"] == 1
            ws.send_text(f"ack:{first['sequence']}")
            expect_rejection(ws, "duplicate", 1008)
        after = client.get("/lab/status").json()["acknowledgements"]
        assert after["acknowledged"] == before["acknowledged"] + 1
        assert after["duplicate"] == before["duplicate"] + 1


class SingleFrameNative:
    """Publishes exactly one frame, then nothing: the session waits for a frame."""

    owner = None

    async def start(self, view, image_format, slot, owner=None):
        self.owner = owner
        slot.publish_native(
            b"\x89PNG\r\n\x1a\nexample", {"width": 1, "height": 1, "mime": "image/png"}
        )

    async def stop(self):
        self.owner = None

    def metrics(self):
        return {}

    def status(self):
        return {"state": "idle" if self.owner is None else "active"}


@pytest.mark.parametrize(
    "send, code, close_code",
    [
        (lambda ws, m: ws.send_text(f"ack:{m['sequence']}"), "duplicate", 1008),
        (lambda ws, m: ws.send_text(f"ack:{m['sequence'] + 1}"), "unexpected", 1008),
        (lambda ws, m: ws.send_text("hello"), "invalid", 1008),
        (lambda ws, m: ws.send_bytes(b"\x00"), "binary", 1003),
    ],
)
def test_messages_during_frame_wait_are_explicit_violations(monkeypatch, send, code, close_code):
    monkeypatch.setattr(lab, "native", SingleFrameNative())
    with TestClient(lab.app, base_url="http://localhost:18100") as client:
        with client.websocket_connect(
            "ws://localhost:18100/lab/preview/left?source=native", headers=ORIGIN
        ) as ws:
            frame = receive_frame(ws)
            ws.send_text(f"ack:{frame['sequence']}")  # valid: now waiting for a frame
            send(ws, frame)
            expect_rejection(ws, code, close_code)
        assert not lab.clients and lab.native.owner is None


def test_late_ack_is_never_processed(monkeypatch):
    monkeypatch.setattr(lab, "ACK_TIMEOUT", 0.2)
    with TestClient(lab.app, base_url="http://localhost:18100") as client:
        before = client.get("/lab/status").json()["acknowledgements"]
        with client.websocket_connect(
            "ws://localhost:18100/lab/preview/left", headers=ORIGIN
        ) as ws:
            frame = receive_frame(ws)
            disconnect = closed(ws)  # blocks until the ACK deadline closes the session
            assert disconnect.code == 1008 and disconnect.reason == "ack_timeout"
            assert frame["sequence"] >= 1
        after = client.get("/lab/status").json()["acknowledgements"]
        assert after["timeouts"] == before["timeouts"] + 1
        assert after["acknowledged"] == before["acknowledged"]
        assert not lab.clients


def test_client_disconnect_during_ack_wait_is_not_a_violation():
    with TestClient(lab.app, base_url="http://localhost:18100") as client:
        before = client.get("/lab/status").json()["acknowledgements"]
        with client.websocket_connect(
            "ws://localhost:18100/lab/preview/left", headers=ORIGIN
        ) as ws:
            receive_frame(ws)
            ws.close()
        after = client.get("/lab/status").json()["acknowledgements"]
        for key in ("invalid", "duplicate", "unexpected"):
            assert after[key] == before[key]
        assert not lab.clients


def test_reader_stops_even_if_wait_for_absorbs_cancellation(monkeypatch):
    """REM-005: on Python 3.10 a cancel racing a completed record was swallowed."""

    async def scenario():
        gate = asyncio.Event()
        calls = 0

        async def fake_read(reader):
            nonlocal calls
            calls += 1
            if calls == 1:
                await gate.wait()
                return {"type": "status", "publishers": 1}, b""
            await asyncio.Event().wait()  # no further records ever arrive

        monkeypatch.setattr(supervisor, "read_record", fake_read)
        monkeypatch.setattr(supervisor, "RECORD_TIMEOUT", 3600)
        active = supervisor.NativeSupervisor(FAKE)
        active.process = type("Pipe", (), {"stdout": None})()
        task = asyncio.create_task(active.read_frames(lab.LatestFrame(), "left"))
        for _ in range(3):
            await asyncio.sleep(0)  # scheduling yields only: reach the gate
        active.stopping = True
        gate.set()  # record completes in the same iteration as the cancel
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=5)
        assert task in done, "reader kept running after cancellation"
        assert calls == 1

    asyncio.run(scenario())


# ---- REM-015: stacked NV12 combined view (1088 x 2560) -----------------------
import struct as _struct  # noqa: E402
import zlib as _zlib  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import native_worker as worker  # noqa: E402


def nv12(width, height, step=None):
    step = step or width
    luma = bytes((x + 3 * y) % 251 for y in range(height) for x in range(step))
    return SimpleNamespace(
        width=width,
        height=height,
        step=step,
        encoding="nv12",
        data=luma + bytes(step * height // 2),
    )


def png_rows(png):
    width, height = _struct.unpack("!II", png[16:24])
    length = _struct.unpack("!I", png[33:37])[0]
    raw = _zlib.decompress(png[41 : 41 + length])
    return width, height, [raw[i * (width + 1) + 1 : (i + 1) * (width + 1)] for i in range(height)]


def test_stacked_combined_nv12_is_decimated_to_preview_bounds():
    msg = nv12(1088, 2560)
    png, mime, width, height, encoding = worker.raw_to_png(msg)
    assert (mime, width, height) == ("image/png", 544, 1280)
    assert encoding == "nv12 1/2 of 1088x2560"
    w, h, rows = png_rows(png)
    assert (w, h) == (544, 1280)
    # Every second luma row and column of the source, nothing else.
    for y in (0, 1, 639, 1279):
        assert rows[y] == bytes(msg.data[2 * y * 1088 : (2 * y + 1) * 1088])[::2]


def test_preview_sized_nv12_is_unchanged():
    png, _, width, height, encoding = worker.raw_to_png(nv12(1088, 1280))
    assert (width, height, encoding) == (1088, 1280, "nv12")


@pytest.mark.parametrize("width, height", [(1088, 2562), (1282, 1280), (1088, 2561)])
def test_nv12_beyond_source_bounds_rejected(width, height):
    with pytest.raises(ValueError):
        worker.raw_to_png(nv12(width, height))


def test_non_nv12_bounds_unchanged():
    msg = SimpleNamespace(width=640, height=721, step=640, encoding="mono8", data=bytes(640 * 721))
    with pytest.raises(ValueError, match="raw dimensions exceed limit"):
        worker.raw_to_png(msg)
