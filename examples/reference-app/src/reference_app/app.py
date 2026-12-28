"""FastAPI application factory for the Joinery synthetic reference app (J2-A hardened)."""

from __future__ import annotations

import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from joinery.auth import (
    BodyTooLarge,
    HostPolicy,
    SessionCookieConfig,
    SetupCode,
    SlidingWindowLimiter,
    csrf_matches,
    display_name_errors,
    dummy_verify,
    effective_host_and_scheme,
    normalize_username,
    origin_matches,
    password_errors,
    rate_limited,
    read_bounded_body,
    replay_receive,
    require_scopes,
    resolve_human_actor,
    username_errors,
    validation_error_body,
    verify_password,
)
from joinery.contracts.actor import Actor
from joinery.db.engine import create_db_engine
from joinery.db.maintenance import assert_no_pending_maintenance, read_maintenance_record
from joinery.db.migrations import SchemaState, schema_status, upgrade_database
from joinery.db.readiness import ReadinessReport, check_database_ready, check_storage_writable
from joinery.errors import AppError, ErrorCode, error_body, validation_failed
from joinery.lock import InstanceLock
from joinery.storage import preflight_data_dir
from pydantic import BaseModel, ConfigDict, Field

from . import auth as ref_auth
from . import commands

_SRC_ROOT = Path(__file__).resolve().parent.parent
APP_ROOT = _SRC_ROOT if (_SRC_ROOT / "migrations").is_dir() else _SRC_ROOT.parent
STATIC_INDEX = Path(os.environ.get("JOINERY_STATIC_DIR", str(APP_ROOT / "static"))) / "index.html"
MIGRATIONS_DIR = Path(os.environ.get("JOINERY_MIGRATIONS_DIR", str(APP_ROOT / "migrations")))

DEFAULT_COOKIE_NAME = "reference_app_session"
AUTH_BODY_MAX_BYTES = 8192
ROLE_SCOPES: dict[str, frozenset[str]] = {
    "owner": frozenset({"items:read", "items:write"}),
    "viewer": frozenset({"items:read"}),
}


class SetupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    setup_code: str = Field(min_length=1, max_length=64)
    username: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=512)


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=512)


class CreateCollectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)


class CreateItemBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collection_id: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=2000)


def _env_hosts() -> frozenset[str]:
    raw = os.environ.get("JOINERY_ALLOWED_HOSTS", "")
    base = {"localhost", "127.0.0.1", "[::1]", "testserver"}
    if raw:
        base.update(h.strip().lower() for h in raw.split(",") if h.strip())
    return frozenset(base)


def _env_trusted_proxies() -> frozenset[str]:
    raw = os.environ.get("JOINERY_TRUSTED_PROXIES", "")
    return frozenset(p.strip() for p in raw.split(",") if p.strip())


def _cookie_config_from_env() -> SessionCookieConfig:
    name = os.environ.get("JOINERY_SESSION_COOKIE_NAME", DEFAULT_COOKIE_NAME)
    allow_http = os.environ.get("JOINERY_ALLOW_INSECURE_HTTP", "false").lower() in (
        "1",
        "true",
        "yes",
    )
    if allow_http:
        return SessionCookieConfig(name=name, secure=False, allow_insecure_http=True)
    return SessionCookieConfig(name=name, secure=True, allow_insecure_http=False)


def create_app(
    data_dir: Path | None = None,
    *,
    acquire_lock: bool = True,
    migrations_dir: Path | None = None,
    host_policy: HostPolicy | None = None,
    cookie_config: SessionCookieConfig | None = None,
    setup_ttl_seconds: float = 3600.0,
    login_limit: int = 10,
    setup_limit: int = 10,
    global_auth_limit: int = 60,
    clock: Callable[[], float] = time.time,
    mono_clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    """Build a reference app instance with J2-A hardened human identity."""
    resolved_dir = data_dir or Path(os.environ.get("JOINERY_DATA_DIR", "/data"))
    resolved_migrations = migrations_dir or MIGRATIONS_DIR
    policy = host_policy or HostPolicy(
        allowed_hosts=_env_hosts(), trusted_proxies=_env_trusted_proxies()
    )
    cookies = cookie_config or _cookie_config_from_env()

    preflight_data_dir(resolved_dir)
    db_path = resolved_dir / "db" / "reference.sqlite3"
    engine = create_db_engine(db_path)
    lock = InstanceLock(resolved_dir, holder="reference-app")
    handoff_path = resolved_dir / "locks" / "setup-code.txt"
    setup_code = SetupCode(
        ttl_seconds=setup_ttl_seconds,
        clock=mono_clock,
        handoff_path=handoff_path,
    )
    login_limiter = SlidingWindowLimiter(login_limit, 60.0, clock=mono_clock)
    setup_limiter = SlidingWindowLimiter(setup_limit, 60.0, clock=mono_clock)
    global_limiter = SlidingWindowLimiter(global_auth_limit, 60.0, clock=mono_clock)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if acquire_lock:
            lock.acquire()
        try:
            assert_no_pending_maintenance(resolved_dir)
            upgrade_database(
                engine,
                db_path,
                resolved_migrations,
                data_dir=resolved_dir,
                instance_lock=lock,
            )
            ref_auth.purge_expired_or_revoked_sessions(engine, now=clock())
            if not ref_auth.has_any_user(engine):
                setup_code.issue()
            else:
                handoff_path.unlink(missing_ok=True)
            yield
        finally:
            engine.dispose()
            if acquire_lock:
                lock.release()

    app = FastAPI(title="Joinery Reference App", version="0.1.0.dev0", lifespan=lifespan)
    app.state.engine = engine
    app.state.data_dir = resolved_dir
    app.state.lock = lock
    app.state.setup_code = setup_code
    app.state.cookies = cookies

    def _effective_origin(request: Request) -> tuple[str | None, str | None]:
        client_ip = request.client.host if request.client else None
        return effective_host_and_scheme(
            request.scope["headers"],
            client_ip=client_ip,
            default_scheme=request.url.scheme,
            trusted_proxies=policy.trusted_proxies,
        )

    @app.middleware("http")
    async def _security_middleware(request: Request, call_next: Any) -> Response:
        host, scheme = _effective_origin(request)
        if not policy.host_allowed(host):
            return JSONResponse(
                status_code=400,
                content=error_body(
                    ErrorCode.HOST_NOT_ALLOWED,
                    "Host header is not allowed.",
                    request_id=request.headers.get("x-request-id"),
                ),
            )
        path = request.url.path
        if (
            cookies.secure
            and path.startswith("/api/v1/")
            and path != "/api/v1/setup"
            and scheme != "https"
        ):
            return JSONResponse(
                status_code=403,
                content=error_body(
                    ErrorCode.FORBIDDEN,
                    "HTTPS is required for credential-bearing requests.",
                    request_id=request.headers.get("x-request-id"),
                ),
                headers={"Cache-Control": "no-store"},
            )
        if (
            cookies.secure
            and path == "/api/v1/setup"
            and request.method == "POST"
            and scheme != "https"
        ):
            return JSONResponse(
                status_code=403,
                content=error_body(
                    ErrorCode.FORBIDDEN,
                    "HTTPS is required for credential-bearing requests.",
                    request_id=request.headers.get("x-request-id"),
                ),
                headers={"Cache-Control": "no-store"},
            )
        if path in ("/api/v1/setup", "/api/v1/auth/login", "/api/v1/auth/logout"):
            cl_headers = [
                v.decode("latin-1").strip()
                for k, v in request.scope["headers"]
                if k.lower() == b"content-length"
            ]
            if len(cl_headers) > 1:
                return JSONResponse(
                    status_code=400,
                    content=error_body(
                        ErrorCode.VALIDATION_FAILED,
                        "Ambiguous Content-Length header.",
                        request_id=request.headers.get("x-request-id"),
                    ),
                    headers={"Cache-Control": "no-store"},
                )
            if cl_headers:
                raw_cl = cl_headers[0]
                if not raw_cl.isascii() or not raw_cl.isdigit():
                    return JSONResponse(
                        status_code=400,
                        content=error_body(
                            ErrorCode.VALIDATION_FAILED,
                            "Invalid Content-Length header.",
                            request_id=request.headers.get("x-request-id"),
                        ),
                        headers={"Cache-Control": "no-store"},
                    )
                if int(raw_cl) > AUTH_BODY_MAX_BYTES:
                    return JSONResponse(
                        status_code=413,
                        content=error_body(
                            ErrorCode.REQUEST_TOO_LARGE,
                            "Authentication request body is too large.",
                            request_id=request.headers.get("x-request-id"),
                        ),
                        headers={"Cache-Control": "no-store"},
                    )
            try:
                bounded = await read_bounded_body(request._receive, AUTH_BODY_MAX_BYTES)
            except BodyTooLarge:
                return JSONResponse(
                    status_code=413,
                    content=error_body(
                        ErrorCode.REQUEST_TOO_LARGE,
                        "Authentication request body is too large.",
                        request_id=request.headers.get("x-request-id"),
                    ),
                    headers={"Cache-Control": "no-store"},
                )
            request._receive = replay_receive(bounded)
        response: Response = await call_next(request)
        if path.startswith("/api/v1/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=validation_error_body(
                exc.errors(), request_id=request.headers.get("x-request-id")
            ),
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        hdrs = dict(exc.headers)
        if request.url.path.startswith("/api/v1/"):
            hdrs["Cache-Control"] = "no-store"
        return JSONResponse(
            status_code=exc.status,
            content=error_body(
                exc.code,
                exc.message,
                details=exc.details,
                hint=exc.hint,
                request_id=request.headers.get("x-request-id"),
            ),
            headers=hdrs,
        )

    def _require_same_origin(request: Request) -> None:
        origins = [
            v.decode("latin-1").strip()
            for k, v in request.scope["headers"]
            if k.lower() == b"origin"
        ]
        if len(origins) != 1:
            raise AppError(403, ErrorCode.CSRF_FAILED, "Untrusted or missing Origin header.")
        host, scheme = _effective_origin(request)
        if not origin_matches(origins[0], host, scheme):
            raise AppError(403, ErrorCode.CSRF_FAILED, "Untrusted or missing Origin header.")

    def _set_session_cookie(response: Response, raw_token: str) -> None:
        response.set_cookie(
            key=cookies.name,
            value=raw_token,
            max_age=cookies.max_age,
            path=cookies.path,
            httponly=True,
            secure=cookies.secure,
            samesite=cookies.samesite,
        )

    def _clear_session_cookie(response: Response) -> None:
        response.delete_cookie(
            key=cookies.name,
            path=cookies.path,
            httponly=True,
            secure=cookies.secure,
            samesite=cookies.samesite,
        )

    def _require_session(request: Request) -> ref_auth.SessionInfo:
        raw = request.cookies.get(cookies.name)
        if not raw:
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Authentication required.")
        info = ref_auth.lookup_session(engine, raw, now=clock())
        if info is None:
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Invalid or expired session.")
        return info

    def _resolve_actor(request: Request) -> tuple[ref_auth.SessionInfo, Actor]:
        info = _require_session(request)
        actor = resolve_human_actor(
            user_id=info.user.id,
            role=info.user.role,
            disabled=info.user.disabled,
            role_scopes=ROLE_SCOPES,
        )
        return info, actor

    def require_read_actor(request: Request) -> Actor:
        _info, actor = _resolve_actor(request)
        require_scopes(actor, ("items:read",))
        return actor

    def require_write_actor(request: Request) -> Actor:
        _require_same_origin(request)
        info, actor = _resolve_actor(request)
        if not csrf_matches(info.csrf_token, request.headers.get("x-csrf-token")):
            raise AppError(403, ErrorCode.CSRF_FAILED, "Missing or invalid CSRF token.")
        require_scopes(actor, ("items:write",))
        return actor

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> JSONResponse:
        db_ok = check_database_ready(engine)
        storage_ok = check_storage_writable(resolved_dir / "locks")
        try:
            st = schema_status(engine, resolved_migrations)
            schema_ok = st.state == SchemaState.UP_TO_DATE
            schema_label = "ok" if schema_ok else st.state.value
        except Exception:
            schema_ok = False
            schema_label = "error"
        try:
            maint_ok = read_maintenance_record(resolved_dir) is None
            maint_label = "ok" if maint_ok else "pending"
        except Exception:
            maint_ok = False
            maint_label = "pending"
        report = ReadinessReport(
            ready=db_ok and storage_ok and schema_ok and maint_ok,
            checks={
                "database": "ok" if db_ok else "fail",
                "storage": "ok" if storage_ok else "fail",
                "schema": schema_label,
                "maintenance": maint_label,
            },
        )
        return JSONResponse(status_code=200 if report.ready else 503, content=report.as_dict())

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(STATIC_INDEX.read_text(encoding="utf-8"))

    @app.get("/api/v1/setup")
    def setup_status() -> dict[str, bool]:
        return {"setup_required": not ref_auth.has_any_user(engine)}

    @app.post("/api/v1/setup", status_code=201)
    def setup_claim(body: SetupBody, request: Request, response: Response) -> dict[str, Any]:
        _require_same_origin(request)
        client_key = request.client.host if request.client else "unknown"
        gwait = global_limiter.consume("__global__")
        if gwait is not None:
            raise rate_limited(gwait)
        wait = setup_limiter.consume(client_key)
        if wait is not None:
            raise rate_limited(wait)
        if ref_auth.has_any_user(engine):
            raise AppError(409, ErrorCode.FORBIDDEN, "Instance has already been claimed.")
        if not setup_code.verify(body.setup_code):
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Invalid or expired setup code.")

        username = normalize_username(body.username)
        display_name = body.display_name.strip()
        errs = [
            *username_errors(username, ("body", "username")),
            *display_name_errors(display_name, ("body", "display_name")),
            *password_errors(body.password, username, ("body", "password")),
        ]
        if errs:
            raise validation_failed(errs)

        user, issued = ref_auth.claim_owner(
            engine,
            username=username,
            display_name=display_name,
            password=body.password,
            now=clock(),
        )
        setup_code.discard()
        _set_session_cookie(response, issued.raw_token)
        return {"user": user.as_dict(), "csrf_token": issued.csrf_token}

    @app.post("/api/v1/auth/login")
    def login(body: LoginBody, request: Request, response: Response) -> dict[str, Any]:
        _require_same_origin(request)
        client_key = request.client.host if request.client else "unknown"
        gwait = global_limiter.consume("__global__")
        if gwait is not None:
            raise rate_limited(gwait)
        wait = login_limiter.consume(client_key)
        if wait is not None:
            raise rate_limited(wait)

        username = normalize_username(body.username)
        found = ref_auth.get_user_for_login(engine, username)
        if found is None or found[0].disabled:
            dummy_verify(body.password)
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Invalid username or password.")
        user, pw_hash = found
        if not verify_password(pw_hash, body.password).ok:
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Invalid username or password.")

        old_raw = request.cookies.get(cookies.name)
        if old_raw:
            old_info = ref_auth.lookup_session(engine, old_raw, now=clock())
            if old_info is not None:
                ref_auth.revoke_session(engine, old_info.session_id, now=clock())

        ref_auth.purge_expired_or_revoked_sessions(engine, now=clock())
        issued = ref_auth.create_session(engine, user.id, now=clock())
        _set_session_cookie(response, issued.raw_token)
        return {"user": user.as_dict(), "csrf_token": issued.csrf_token}

    @app.post("/api/v1/auth/logout")
    def logout(request: Request, response: Response) -> dict[str, str]:
        _require_same_origin(request)
        info = _require_session(request)
        if not csrf_matches(info.csrf_token, request.headers.get("x-csrf-token")):
            raise AppError(403, ErrorCode.CSRF_FAILED, "Missing or invalid CSRF token.")
        ref_auth.revoke_session(engine, info.session_id, now=clock())
        _clear_session_cookie(response)
        return {"status": "logged_out"}

    @app.get("/api/v1/auth/me")
    def auth_me(request: Request) -> dict[str, Any]:
        info = _require_session(request)
        return {"user": info.user.as_dict(), "csrf_token": info.csrf_token}

    @app.get("/api/v1/collections")
    def list_collections(actor: Actor = Depends(require_read_actor)) -> dict[str, Any]:
        del actor
        return {"items": commands.list_collections(engine)}

    @app.post("/api/v1/collections", status_code=201)
    def create_collection(
        body: CreateCollectionBody,
        actor: Actor = Depends(require_write_actor),
    ) -> dict[str, Any]:
        del actor
        return commands.create_collection(
            engine, commands.CreateCollectionCommand(title=body.title)
        )

    @app.get("/api/v1/items")
    def list_items(actor: Actor = Depends(require_read_actor)) -> dict[str, Any]:
        del actor
        return {"items": commands.list_items(engine)}

    @app.post("/api/v1/items", status_code=201)
    def create_item(
        body: CreateItemBody,
        actor: Actor = Depends(require_write_actor),
    ) -> dict[str, Any]:
        del actor
        return commands.create_item(
            engine,
            commands.CreateItemCommand(
                collection_id=body.collection_id,
                name=body.name,
                note=body.note,
            ),
        )

    return app
