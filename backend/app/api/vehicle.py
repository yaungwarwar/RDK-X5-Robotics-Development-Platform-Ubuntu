"""Vehicle routes: BlueOS-style Autopilot Firmware and MAVLink Inspector (v0.3.0)."""

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from app.adapters.unit_control import ControlError
from app.adapters.vehicle import Board, SitlChoice, VehicleError
from app.api.control import guard, read_body

HEADER = "vehicle-control"
router = APIRouter()


class FirmwareBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    vehicle: str = Field(pattern=r"^(copter|plane|rover)$")
    channel: str = Field(pattern=r"^(stable|beta|dev)$")


def _call(fn, *args):
    try:
        return fn(*args)
    except (VehicleError, ControlError) as error:
        raise HTTPException(error.status, str(error)) from None


async def _call_async(fn, *args):
    # systemctl and file writes block; keep them off the event loop.
    return await run_in_threadpool(_call, fn, *args)


@router.get("/api/v1/vehicle")
def vehicle_status(request: Request):
    return request.app.state.vehicle.status() | {"telemetry": request.app.state.mavlink.summary()}


@router.get("/api/v1/mavlink/messages")
def mavlink_messages(request: Request):
    return request.app.state.mavlink.inspector()


@router.post("/api/v1/vehicle/board")
async def vehicle_board(request: Request):
    guard(request, HEADER, body=True)
    board = await read_body(request, Board)
    return await _call_async(request.app.state.vehicle.set_board, board)


@router.post("/api/v1/vehicle/sitl")
async def vehicle_sitl(request: Request):
    guard(request, HEADER, body=True)
    choice = await read_body(request, SitlChoice)
    return await _call_async(request.app.state.vehicle.set_sitl, choice)


@router.post("/api/v1/vehicle/firmware")
async def vehicle_firmware(request: Request):
    guard(request, HEADER, body=True)
    body = await read_body(request, FirmwareBody)
    return await _call_async(request.app.state.vehicle.install_firmware, body.vehicle, body.channel)


@router.post("/api/v1/vehicle/autopilot/{action}")
def vehicle_autopilot(action: str, request: Request):
    guard(request, HEADER)
    if action not in ("start", "stop", "restart"):
        raise HTTPException(404, "Unknown autopilot action")
    return _call(request.app.state.vehicle.autopilot, action)
