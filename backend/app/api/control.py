"""Shared guard for every write path, plus the operator login routes (v0.3.0).

A write request must:
1. come from an exactly allowed browser Origin (CSRF guard),
2. carry the fixed ``x-rdk-request`` header for that feature (blocks simple
   cross-site form posts, which cannot set custom headers),
3. stay within a 1 KiB body (or have no body where none is expected), and
4. when ``auth.enabled``, present a valid operator session cookie.
"""

import json

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.adapters.auth import COOKIE, MAX_PASSWORD, AuthError

CONTROL_HEADER = "x-rdk-request"
MAX_BODY = 1024

router = APIRouter()


def guard(request: Request, header_value: str, body: bool = False, auth: bool = True):
    settings = request.app.state.settings
    if request.headers.get("origin") not in settings.allowed_origins:
        raise HTTPException(403, "Origin not allowed for control")
    if request.headers.get(CONTROL_HEADER) != header_value:
        raise HTTPException(403, "Missing control request header")
    length = int(request.headers.get("content-length") or 0)
    if not body and length > 0:
        raise HTTPException(400, "This action takes no request body")
    if length > MAX_BODY:
        raise HTTPException(413, "Request body too large")
    if auth:
        require_operator(request)


def require_operator(request: Request):
    authenticator = request.app.state.auth
    if authenticator.enabled and not authenticator.valid(request.cookies.get(COOKIE)):
        raise HTTPException(401, "Operator login required")


async def read_body(request: Request, model: type[BaseModel]):
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, "Request body too large")
    try:
        return model.model_validate(json.loads(raw or b"null"))
    except (ValueError, ValidationError) as error:
        detail = (
            error.errors(include_url=False, include_context=False)
            if isinstance(error, ValidationError)
            else None
        )
        raise HTTPException(422, detail or "Request body must be JSON") from None


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    password: str = Field(min_length=1, max_length=MAX_PASSWORD)


@router.get("/api/v1/auth/status")
def auth_status(request: Request):
    return request.app.state.auth.status(request.cookies.get(COOKIE))


@router.post("/api/v1/auth/login")
async def auth_login(request: Request, response: Response):
    guard(request, "auth", body=True, auth=False)
    body = await read_body(request, LoginBody)
    authenticator = request.app.state.auth
    try:
        token = authenticator.login(body.password)
    except AuthError as error:
        raise HTTPException(error.status, str(error)) from None
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(authenticator.lifetime),
        httponly=True,
        samesite="strict",
        path="/",
        # Plain HTTP on loopback/hotspot; TLS is a documented follow-up.
        secure=False,
    )
    return authenticator.status(token)


@router.post("/api/v1/auth/logout")
def auth_logout(request: Request, response: Response):
    guard(request, "auth", auth=False)
    request.app.state.auth.logout(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict")
    return request.app.state.auth.status(None)
