"""Video Streams routes (BlueOS-style)."""

import ipaddress

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from app.adapters.unit_control import ControlError
from app.adapters.video import VideoConfig
from app.api.control import guard, read_body

HEADER = "video-control"
router = APIRouter()


def _call(fn, *args):
    try:
        return fn(*args)
    except ControlError as error:
        raise HTTPException(error.status, str(error)) from None


def client_address(request: Request):
    """The browser's IPv4 address, so "Use this computer" can fill a destination. Behind the
    local Nginx the peer is 127.0.0.1 and Nginx passes the real peer in X-Real-IP."""
    peer = request.client.host if request.client else None
    if peer in ("127.0.0.1", "::1"):
        peer = request.headers.get("x-real-ip") or peer
    try:
        address = ipaddress.ip_address(peer or "")
    except ValueError:
        return None
    return str(address) if address.version == 4 and not address.is_loopback else None


@router.get("/api/v1/video")
def video_status(request: Request):
    return request.app.state.video.status() | {"client_address": client_address(request)}


@router.post("/api/v1/video/config")
async def video_config(request: Request):
    guard(request, HEADER, body=True)
    config = await read_body(request, VideoConfig)
    return await run_in_threadpool(_call, request.app.state.video.set_config, config)


@router.post("/api/v1/video/{action}")
async def video_action(action: str, request: Request):
    guard(request, HEADER)
    if action not in ("start", "stop"):
        raise HTTPException(404, "Unknown video action")
    return await run_in_threadpool(_call, request.app.state.video.act, action)
