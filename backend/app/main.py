from app.version import VERSION
import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from app.adapters.hardware import NativeHardware
from app.adapters.mock import MockHardware, MockRos2
from app.adapters.ros2 import Ros2Adapter
from app.adapters.camera_control import CameraControl, MockCameraControl
from app.api.routes import router
from app.api.control import router as control_router
from app.api.vehicle import router as vehicle_router
from app.api.video import router as video_router
from app.adapters.auth import Auth
from app.adapters.state import StateDir
from app.adapters.mavlink_client import MavlinkClient
from app.adapters.sitl import SitlInstaller
from app.adapters.vehicle import VehicleManager
from app.adapters.vehicle_mock import MockMavlink, MockVehicleManager
from app.adapters.video import MockVideoManager, VideoManager
from app.collectors.monitor import Monitor
from app.config.settings import load_settings


def create_app(
    settings=None,
    hardware=None,
    ros2=None,
    camera_control=None,
    vehicle=None,
    mavlink=None,
    video=None,
):
    settings = settings or load_settings()
    state = StateDir(settings.resolved_state_dir())
    auth = Auth(settings.auth.enabled, state, settings.auth.session_hours)
    if settings.mode == "mock":
        vehicle = vehicle or MockVehicleManager(settings)
        mavlink = mavlink or MockMavlink(vehicle, settings.vehicle.heartbeat_stale_seconds)
    else:
        vehicle = vehicle or VehicleManager(settings, state, SitlInstaller(state))
        mavlink = mavlink or MavlinkClient(
            settings.vehicle.backend_udp_port,
            settings.vehicle.heartbeat_stale_seconds,
            enabled=settings.vehicle.enabled,
        )
    camera_control = camera_control or (
        MockCameraControl(settings.camera_control_enabled)
        if settings.mode == "mock"
        else CameraControl(settings.camera_control_enabled)
    )
    video = video or (
        MockVideoManager(settings.video.enabled, state, camera=camera_control)
        if settings.mode == "mock"
        else VideoManager(settings.video.enabled, state, camera=camera_control)
    )
    hardware = hardware or (
        MockHardware()
        if settings.mode == "mock"
        else NativeHardware(settings.storage_paths, temperature_settings=settings)
    )
    ros2 = ros2 or (
        MockRos2()
        if settings.mode == "mock"
        else Ros2Adapter(
            settings.ros2_enabled,
            settings.ros2_interval_seconds,
            settings.ros2_probe_timeout_seconds,
        )
    )
    monitor = Monitor(hardware, ros2, settings, vehicle=mavlink)

    @asynccontextmanager
    async def lifespan(app):
        mavlink.start()
        await asyncio.to_thread(vehicle.resume)
        await monitor.start()
        try:
            yield
        finally:
            await monitor.stop()
            mavlink.stop()

    app = FastAPI(
        title="RDK Control Center",
        version=VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.monitor = monitor
    app.state.camera_control = camera_control
    app.state.auth = auth
    app.state.state = state
    app.state.vehicle = vehicle
    app.state.mavlink = mavlink
    app.state.video = video
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_methods=["GET"],
        allow_headers=[],
        allow_credentials=False,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers.update(
            {
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
            }
        )
        return response

    app.include_router(router)
    app.include_router(control_router)
    app.include_router(vehicle_router)
    app.include_router(video_router)
    return app


app = create_app()
