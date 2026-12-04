"""Vehicle routes: BlueOS-style Autopilot Firmware, MAVLink Inspector, Autopilot Parameters
and Vehicle Setup."""

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from app.adapters.parameters import ParameterError
from app.adapters.unit_control import ControlError
from app.adapters.vehicle import Board, SitlChoice, VehicleError
from app.api.control import guard, read_body

HEADER = "vehicle-control"
router = APIRouter()


class FirmwareBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    vehicle: str = Field(pattern=r"^(copter|plane|rover)$")
    channel: str = Field(pattern=r"^(stable|beta|dev)$")


class ParameterBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[A-Z0-9_]{1,16}$")
    value: int | float


def _call(fn, *args):
    try:
        return fn(*args)
    except (VehicleError, ControlError, ParameterError) as error:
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


@router.get("/api/v1/parameters")
def parameters(request: Request):
    return request.app.state.mavlink.parameters()


@router.post("/api/v1/parameters/refresh")
def parameters_refresh(request: Request):
    guard(request, HEADER)
    return _call(request.app.state.mavlink.refresh_parameters)


@router.post("/api/v1/parameters/set")
async def parameters_set(request: Request):
    guard(request, HEADER, body=True)
    body = await read_body(request, ParameterBody)
    # Waits for the autopilot's PARAM_VALUE read-back (up to two 3 s attempts).
    return await _call_async(request.app.state.mavlink.set_parameter, body.name, body.value)


@router.post("/api/v1/vehicle/command/{kind}")
def vehicle_command(kind: str, request: Request):
    guard(request, HEADER)
    return _call(request.app.state.mavlink.command, kind)


@router.get("/api/v1/vehicle/statustext")
def vehicle_statustext(request: Request, after: int = 0):
    return request.app.state.mavlink.statustext(max(0, after))
