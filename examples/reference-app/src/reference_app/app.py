"""FastAPI application factory for the Joinery reference app (J2-A + J2-B hardened)."""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from threading import BoundedSemaphore
from typing import Any

from anyio import fail_after
from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from joinery.assets import Assets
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
    extract_bearer_token,
    normalize_username,
    origin_matches,
    password_errors,
    rate_limited,
    read_bounded_body,
    replay_receive,
    require_human_actor,
    require_resource_access,
    require_scopes,
    resolve_agent_actor,
    resolve_human_actor,
    username_errors,
    validation_error_body,
    verify_password,
)
from joinery.commands import MutationOptions, MutationOutcome, Pipeline
from joinery.contracts.actor import Actor, ActorKind
from joinery.db.engine import create_db_engine
from joinery.db.maintenance import assert_no_pending_maintenance, read_maintenance_record
from joinery.db.migrations import SchemaState, schema_status, upgrade_database
from joinery.db.readiness import ReadinessReport, check_database_ready, check_storage_writable
from joinery.errors import AppError, ErrorCode, error_body, validation_failed
from joinery.images import MAX_UPLOAD, normalize
from joinery.lock import InstanceLock
from joinery.proposals import ProposalOperation, ProposalService
from joinery.storage import preflight_data_dir
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import agents as ref_agents
from . import auth as ref_auth
from . import capabilities as ref_caps
from . import command_store as ref_cmd_store
from . import proposal_store as ref_proposals
from . import search_store as ref_search
from .commands import AttachImage

_SRC_ROOT = Path(__file__).resolve().parent.parent
APP_ROOT = _SRC_ROOT if (_SRC_ROOT / "migrations").is_dir() else _SRC_ROOT.parent
STATIC_INDEX = Path(os.environ.get("JOINERY_STATIC_DIR", str(APP_ROOT / "static"))) / "index.html"
MIGRATIONS_DIR = Path(os.environ.get("JOINERY_MIGRATIONS_DIR", str(APP_ROOT / "migrations")))

DEFAULT_COOKIE_NAME = "reference_app_session"
AUTH_BODY_MAX_BYTES = 8192
_FORBIDDEN_QUERY_CREDS = frozenset({"token", "access_token", "api_key"})

ROLE_SCOPES: dict[str, frozenset[str]] = {
    "owner": frozenset(
        {
            "items:read",
            "items:write",
            "agents:read",
            "agents:manage",
            "audit:read",
            "proposals:review",
            "search:maintain",
        }
    ),
    "viewer": frozenset({"items:read"}),
}
KNOWN_AGENT_SCOPES: frozenset[str] = frozenset({"items:read", "items:write"})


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
    collection_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=2000)


class UpdateCollectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    expected_revision: int | None = Field(default=None, ge=1)


class UpdateItemBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collection_id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=2000)
    expected_revision: int | None = Field(default=None, ge=1)


class RegisterAgentBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)
    scopes: list[str] = Field(default_factory=lambda: ["items:read"], max_length=20)
    resource_grants: list[str] | None = Field(default=None, max_length=50)


class ProposalOpBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op_id: str = Field(min_length=1, max_length=64)
    version: int = Field(default=1, ge=1)
    resource_id: str | None = Field(default=None, max_length=64)
    expected_revision: int | None = Field(default=None, ge=1)
    payload: dict[str, Any] = Field(default_factory=dict)


class SubmitProposalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rationale: str = Field(default="", max_length=500)
    operations: list[ProposalOpBody] = Field(min_length=1, max_length=20)


class ReviewProposalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rationale: str = Field(default="", max_length=500)


class IssueCredentialBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scopes: list[str] | None = Field(default=None, max_length=20)
    ttl_seconds: float = Field(default=ref_agents.DEFAULT_CRED_TTL_SECONDS, gt=0, le=365 * 86400)


def _safe_request_id(request: Request) -> str:
    existing = getattr(request.state, "request_id", None)
    if isinstance(existing, str):
        return existing
    rid = uuid.uuid4().hex
    request.state.request_id = rid
    return rid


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
    enable_mcp: bool | None = None,
    migrations_dir: Path | None = None,
    host_policy: HostPolicy | None = None,
    cookie_config: SessionCookieConfig | None = None,
    token_prefix: str = ref_agents.TOKEN_PREFIX,
    setup_ttl_seconds: float = 3600.0,
    login_limit: int = 10,
    setup_limit: int = 10,
    bearer_limit: int = 60,
    global_auth_limit: int = 120,
    clock: Callable[[], float] = time.time,
    mono_clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    """Build a reference app instance with J2-A human identity and J2-B hardened agents."""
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
    bearer_limiter = SlidingWindowLimiter(bearer_limit, 60.0, clock=mono_clock)
    global_limiter = SlidingWindowLimiter(global_auth_limit, 60.0, clock=mono_clock)
    proposals_store = ref_proposals.SqliteProposalStore()
    review_policy = ref_proposals.ReferenceReviewPolicy()
    search_indexer = ref_search.SqliteFtsSearchIndexer()
    app_registry = ref_caps.build_application_registry()
    proposal_service = ProposalService(
        engine,
        store=proposals_store,
        registry=ref_proposals.build_registry(app_registry),
        audit_store=ref_cmd_store.SqliteAuditStore(),
        idempotency_store=ref_cmd_store.SqliteIdempotencyStore(),
        review_policy=review_policy,
        search_indexer=search_indexer,
        allow_human_self_review=False,
        clock=clock,
    )
    pipeline = Pipeline(
        engine,
        audit_store=ref_cmd_store.SqliteAuditStore(),
        idempotency_store=ref_cmd_store.SqliteIdempotencyStore(),
        review_policy=review_policy,  # type: ignore[arg-type]
        search_indexer=search_indexer,
        proposal_filer=ref_proposals.PipelineProposalFiler(proposals_store),
        clock=clock,
    )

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
            ref_cmd_store.purge_expired_idempotency(engine, now=clock())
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
    app.state.token_prefix = token_prefix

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
        req_id = _safe_request_id(request)
        host, scheme = _effective_origin(request)
        if not policy.host_allowed(host):
            return JSONResponse(
                status_code=400,
                headers={"Cache-Control": "no-store"},
                content=error_body(
                    ErrorCode.HOST_NOT_ALLOWED,
                    "Host header is not allowed.",
                    request_id=req_id,
                ),
            )
        path = request.url.path
        if any(k in _FORBIDDEN_QUERY_CREDS for k in request.query_params):
            return JSONResponse(
                status_code=401,
                content=error_body(
                    ErrorCode.UNAUTHENTICATED,
                    "Credentials must not be supplied in URL query parameters.",
                    request_id=req_id,
                ),
                headers={"Cache-Control": "no-store"},
            )
        if (
            cookies.secure
            and (path.startswith("/api/v1/") or path.rstrip("/") == "/mcp")
            and path != "/api/v1/setup"
            and scheme != "https"
        ):
            return JSONResponse(
                status_code=403,
                content=error_body(
                    ErrorCode.FORBIDDEN,
                    "HTTPS is required for credential-bearing requests.",
                    request_id=req_id,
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
                    request_id=req_id,
                ),
                headers={"Cache-Control": "no-store"},
            )
        if (
            path in ("/api/v1/setup", "/api/v1/auth/login", "/api/v1/auth/logout")
            or path.startswith("/api/v1/agents")
            or path.startswith("/api/v1/proposals")
        ) and request.method in ("POST", "PUT", "PATCH"):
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
                        request_id=req_id,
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
                            request_id=req_id,
                        ),
                        headers={"Cache-Control": "no-store"},
                    )
                if int(raw_cl) > AUTH_BODY_MAX_BYTES:
                    return JSONResponse(
                        status_code=413,
                        content=error_body(
                            ErrorCode.REQUEST_TOO_LARGE,
                            "Request body is too large.",
                            request_id=req_id,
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
                        "Request body is too large.",
                        request_id=req_id,
                    ),
                    headers={"Cache-Control": "no-store"},
                )
            request._receive = replay_receive(bounded)
        response: Response = await call_next(request)
        if path.startswith("/api/v1/") or path.rstrip("/") == "/mcp":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=validation_error_body(exc.errors(), request_id=_safe_request_id(request)),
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
                request_id=_safe_request_id(request),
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
        has_bearer, _ = extract_bearer_token(request.scope["headers"])
        if has_bearer:
            raise AppError(
                401,
                ErrorCode.UNAUTHENTICATED,
                "Bearer credentials are not accepted on human session endpoints.",
            )
        raw = request.cookies.get(cookies.name)
        if not raw:
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Authentication required.")
        info = ref_auth.lookup_session(engine, raw, now=clock())
        if info is None:
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Invalid or expired session.")
        return info

    def _resolve_request_actor(request: Request, *, mutation: bool) -> Actor:
        """Resolve human session OR agent bearer credential with strict separation."""
        has_cookie = bool(request.cookies.get(cookies.name))
        has_bearer, bearer = extract_bearer_token(request.scope["headers"])

        if has_cookie and has_bearer:
            raise AppError(
                401,
                ErrorCode.UNAUTHENTICATED,
                "Ambiguous authentication: provide either a session cookie or a bearer token.",
            )
        if has_bearer:
            client_key = request.client.host if request.client else "unknown"
            gwait = global_limiter.consume("__global__")
            if gwait is not None:
                raise rate_limited(gwait)
            bwait = bearer_limiter.consume(client_key)
            if bwait is not None:
                raise rate_limited(bwait)
            assert bearer is not None
            found = ref_agents.lookup_credential(
                engine, bearer, expected_prefix=token_prefix, now=clock()
            )
            if found is None:
                raise AppError(401, ErrorCode.UNAUTHENTICATED, "Invalid or expired credential.")
            return resolve_agent_actor(
                agent_id=found.agent_id,
                credential_id=found.credential_id,
                sponsor_id=found.sponsor_id,
                agent_disabled=found.agent_disabled,
                sponsor_disabled=found.sponsor_disabled,
                sponsor_role=found.sponsor_role,
                role_scopes=ROLE_SCOPES,
                agent_scopes=found.agent_scopes,
                credential_scopes=found.credential_scopes,
                agent_resources=found.agent_resources,
                sponsor_resources=found.sponsor_resources,
            )

        if mutation:
            _require_same_origin(request)
        info = _require_session(request)
        if mutation and not csrf_matches(info.csrf_token, request.headers.get("x-csrf-token")):
            raise AppError(403, ErrorCode.CSRF_FAILED, "Missing or invalid CSRF token.")
        return resolve_human_actor(
            user_id=info.user.id,
            role=info.user.role,
            disabled=info.user.disabled,
            role_scopes=ROLE_SCOPES,
            resource_grants=info.user.resource_grants,
        )

    def require_read_actor(request: Request) -> Actor:
        actor = _resolve_request_actor(request, mutation=False)
        require_scopes(actor, ("items:read",))
        return actor

    def require_write_actor(request: Request) -> Actor:
        actor = _resolve_request_actor(request, mutation=True)
        require_scopes(actor, ("items:write",))
        return actor

    def require_agents_read(request: Request) -> Actor:
        actor = _resolve_request_actor(request, mutation=False)
        require_human_actor(actor)
        require_scopes(actor, ("agents:read",))
        return actor

    def require_agents_manage(request: Request) -> Actor:
        actor = _resolve_request_actor(request, mutation=True)
        require_human_actor(actor)
        require_scopes(actor, ("agents:manage",))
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
        has_bearer, _ = extract_bearer_token(request.scope["headers"])
        if has_bearer:
            raise AppError(
                401, ErrorCode.UNAUTHENTICATED, "Bearer credentials are not accepted on setup."
            )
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
        has_bearer, _ = extract_bearer_token(request.scope["headers"])
        if has_bearer:
            raise AppError(
                401, ErrorCode.UNAUTHENTICATED, "Bearer credentials are not accepted on login."
            )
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

    # --- Human-only, administratively authorized agent endpoints (J2-B hardened) ---

    @app.get("/api/v1/agents")
    def list_agents(actor: Actor = Depends(require_agents_read)) -> dict[str, Any]:
        del actor
        return {"items": ref_agents.list_agents(engine)}

    @app.post("/api/v1/agents", status_code=201)
    def register_agent(
        body: RegisterAgentBody,
        actor: Actor = Depends(require_agents_manage),
    ) -> dict[str, Any]:
        req_scopes = frozenset(body.scopes)
        if not req_scopes.issubset(KNOWN_AGENT_SCOPES):
            raise AppError(
                422,
                ErrorCode.VALIDATION_FAILED,
                "One or more requested agent scopes are not recognized.",
            )
        req_resources = (
            frozenset(body.resource_grants) if body.resource_grants is not None else None
        )
        return ref_agents.register_agent(
            engine,
            actor_id=actor.id,
            role_scopes=ROLE_SCOPES,
            name=body.name.strip(),
            description=body.description.strip(),
            scopes=req_scopes,
            resource_grants=req_resources,
        )

    @app.post("/api/v1/agents/{agent_id}/disable")
    def disable_agent(
        agent_id: str,
        actor: Actor = Depends(require_agents_manage),
    ) -> dict[str, str]:
        ref_agents.set_agent_disabled(
            engine, agent_id, actor_id=actor.id, role_scopes=ROLE_SCOPES, disabled=True
        )
        return {"status": "disabled"}

    @app.post("/api/v1/agents/{agent_id}/enable")
    def enable_agent(
        agent_id: str,
        actor: Actor = Depends(require_agents_manage),
    ) -> dict[str, str]:
        ref_agents.set_agent_disabled(
            engine, agent_id, actor_id=actor.id, role_scopes=ROLE_SCOPES, disabled=False
        )
        return {"status": "enabled"}

    @app.post("/api/v1/agents/{agent_id}/credentials", status_code=201)
    def issue_agent_credential(
        agent_id: str,
        body: IssueCredentialBody,
        actor: Actor = Depends(require_agents_manage),
    ) -> dict[str, Any]:
        cred_scopes = frozenset(body.scopes) if body.scopes is not None else None
        if cred_scopes is not None and not cred_scopes.issubset(KNOWN_AGENT_SCOPES):
            raise AppError(
                422,
                ErrorCode.VALIDATION_FAILED,
                "One or more requested credential scopes are not recognized.",
            )
        tok, expires_at = ref_agents.issue_credential(
            engine,
            agent_id,
            actor_id=actor.id,
            role_scopes=ROLE_SCOPES,
            prefix=token_prefix,
            scopes=cred_scopes,
            ttl_seconds=body.ttl_seconds,
            now=clock(),
        )
        return {
            "credential_id": tok.credential_id,
            "prefix": tok.prefix,
            "token": tok.raw_token,
            "expires_at": expires_at,
        }

    @app.post("/api/v1/agents/{agent_id}/credentials/{cred_id}/rotate", status_code=201)
    def rotate_agent_credential(
        agent_id: str,
        cred_id: str,
        actor: Actor = Depends(require_agents_manage),
    ) -> dict[str, Any]:
        tok, expires_at = ref_agents.rotate_credential(
            engine,
            agent_id,
            cred_id,
            actor_id=actor.id,
            role_scopes=ROLE_SCOPES,
            prefix=token_prefix,
            now=clock(),
        )
        return {
            "credential_id": tok.credential_id,
            "prefix": tok.prefix,
            "token": tok.raw_token,
            "expires_at": expires_at,
        }

    @app.post("/api/v1/agents/{agent_id}/credentials/{cred_id}/revoke")
    def revoke_agent_credential(
        agent_id: str,
        cred_id: str,
        actor: Actor = Depends(require_agents_manage),
    ) -> dict[str, str]:
        ref_agents.revoke_credential(
            engine,
            agent_id,
            cred_id,
            actor_id=actor.id,
            role_scopes=ROLE_SCOPES,
            now=clock(),
        )
        return {"status": "revoked"}

    def _extract_idempotency_key(request: Request) -> str | None:
        vals = [
            v.decode("latin-1").strip()
            for k, v in request.scope["headers"]
            if k.lower() == b"idempotency-key"
        ]
        if len(vals) > 1:
            raise AppError(
                400, ErrorCode.VALIDATION_FAILED, "Ambiguous duplicate Idempotency-Key header."
            )
        return vals[0] if vals else None

    def _tx_revalidator(request: Request, *, mutation: bool) -> Callable[[Any, float], Actor]:
        del mutation
        has_cookie = bool(request.cookies.get(cookies.name))
        raw_cookie = request.cookies.get(cookies.name)
        has_bearer, bearer = extract_bearer_token(request.scope["headers"])

        def _reval(conn: Any, tx_now: float) -> Actor:
            if has_cookie and has_bearer:
                raise AppError(
                    401,
                    ErrorCode.UNAUTHENTICATED,
                    "Ambiguous authentication: provide either a session cookie or a bearer token.",
                )
            if has_bearer:
                assert bearer is not None
                found = ref_agents.lookup_credential_on_conn(
                    conn, bearer, expected_prefix=token_prefix, now=tx_now
                )
                if found is None:
                    raise AppError(401, ErrorCode.UNAUTHENTICATED, "Invalid or expired credential.")
                return resolve_agent_actor(
                    agent_id=found.agent_id,
                    credential_id=found.credential_id,
                    sponsor_id=found.sponsor_id,
                    agent_disabled=found.agent_disabled,
                    sponsor_disabled=found.sponsor_disabled,
                    sponsor_role=found.sponsor_role,
                    role_scopes=ROLE_SCOPES,
                    agent_scopes=found.agent_scopes,
                    credential_scopes=found.credential_scopes,
                    agent_resources=found.agent_resources,
                    sponsor_resources=found.sponsor_resources,
                )
            if not raw_cookie:
                raise AppError(401, ErrorCode.UNAUTHENTICATED, "Authentication required.")
            info = ref_auth.lookup_session_on_conn(conn, raw_cookie, now=tx_now)
            if info is None:
                raise AppError(401, ErrorCode.UNAUTHENTICATED, "Invalid or expired session.")
            return resolve_human_actor(
                user_id=info.user.id,
                role=info.user.role,
                disabled=info.user.disabled,
                role_scopes=ROLE_SCOPES,
                resource_grants=info.user.resource_grants,
            )

        return _reval

    def execute_command(
        request: Request, operation: str, data: dict[str, Any], dry_run: bool, key: str | None
    ) -> MutationOutcome:
        return pipeline.run(
            app_registry.build_command(operation, data),
            actor_revalidator=_tx_revalidator(request, mutation=True),
            request_id=_safe_request_id(request),
            options=MutationOptions(
                idempotency_key=key,
                expected_revision=data.get("expected_revision"),
                dry_run=dry_run,
            ),
        )

    def _mut_response(outcome: Any, status_code: int) -> JSONResponse:
        hdrs = {}
        if outcome.replayed:
            hdrs["X-Idempotent-Replay"] = "true"
        body = dict(outcome.result)
        if outcome.review_required and not outcome.dry_run:
            return JSONResponse(status_code=202, content=body, headers=hdrs)
        if outcome.dry_run:
            return JSONResponse(
                status_code=200,
                content={
                    "dry_run": True,
                    "review_required": outcome.review_required,
                    "preview": body,
                },
                headers=hdrs,
            )
        return JSONResponse(status_code=status_code, content=body, headers=hdrs)

    def require_audit_read(request: Request) -> Actor:
        actor = _resolve_request_actor(request, mutation=False)
        require_human_actor(actor)
        require_scopes(
            actor,
            (
                "audit:read",
                "proposals:review",
                "search:maintain",
            ),
        )
        if actor.resource_grants is not None:
            raise AppError(403, ErrorCode.FORBIDDEN, "Audit history requires unrestricted access.")
        return actor

    @app.get("/api/v1/capabilities")
    def get_capabilities(request: Request) -> dict[str, Any]:
        actor = _resolve_request_actor(request, mutation=False)
        return app_registry.export_catalog(
            include_human_only=(actor.kind == ActorKind.USER),
            actor_scopes=actor.scopes,
        )

    @app.get("/api/v1/search")
    def search(
        q: str = "",
        entity_type: str | None = None,
        limit: int = 20,
        offset: int = 0,
        actor: Actor = Depends(require_read_actor),
    ) -> dict[str, Any]:
        spec = app_registry.get("search.query")
        try:
            validated = spec.input_model.model_validate(
                {"q": q, "entity_type": entity_type, "limit": limit, "offset": offset}
            )
        except Exception as exc:
            raise AppError(422, ErrorCode.VALIDATION_FAILED, "Invalid search parameters.") from exc
        assert spec.query_handler is not None
        res: dict[str, Any] = spec.query_handler(engine, actor, **validated.model_dump())
        return res

    def require_search_maintain(request: Request) -> Actor:
        actor = _resolve_request_actor(request, mutation=True)
        require_human_actor(actor)
        require_scopes(actor, ("search:maintain",))
        if actor.resource_grants is not None:
            raise AppError(403, ErrorCode.FORBIDDEN, "Search rebuild requires unrestricted access.")
        return actor

    @app.post("/api/v1/search/rebuild")
    def rebuild_search(
        request: Request,
        actor: Actor = Depends(require_search_maintain),
    ) -> dict[str, int]:
        return ref_search.rebuild_search_index(
            engine,
            revalidate=_tx_revalidator(request, mutation=True),
            audit_store=ref_cmd_store.SqliteAuditStore(),
            request_id=_safe_request_id(request),
            clock=clock,
        )

    @app.get("/api/v1/audit")
    def get_audit(
        limit: int = 50,
        offset: int = 0,
        actor: Actor = Depends(require_audit_read),
    ) -> dict[str, Any]:
        del actor
        return {"items": ref_cmd_store.list_audit_events(engine, limit=limit, offset=offset)}

        # --- Collections & items (filtered at the SQL query boundary) ---

    @app.get("/api/v1/collections")
    def list_collections(actor: Actor = Depends(require_read_actor)) -> dict[str, Any]:
        handler = app_registry.get("collections.list").query_handler
        assert handler is not None
        result: dict[str, Any] = handler(engine, actor)
        return result

    @app.post("/api/v1/collections", status_code=201)
    def create_collection(
        body: CreateCollectionBody,
        request: Request,
        dry_run: bool = False,
        actor: Actor = Depends(require_write_actor),
    ) -> JSONResponse:
        del actor
        outcome = execute_command(
            request,
            "collections.create",
            {**body.model_dump()},
            dry_run,
            _extract_idempotency_key(request),
        )
        return _mut_response(outcome, 201)

    @app.patch("/api/v1/collections/{collection_id}")
    def update_collection(
        collection_id: str,
        body: UpdateCollectionBody,
        request: Request,
        dry_run: bool = False,
        actor: Actor = Depends(require_write_actor),
    ) -> JSONResponse:
        del actor
        outcome = execute_command(
            request,
            "collections.update",
            {"collection_id": collection_id, **body.model_dump()},
            dry_run,
            _extract_idempotency_key(request),
        )
        return _mut_response(outcome, 200)

    @app.get("/api/v1/items")
    def list_items(actor: Actor = Depends(require_read_actor)) -> dict[str, Any]:
        handler = app_registry.get("items.list").query_handler
        assert handler is not None
        result: dict[str, Any] = handler(engine, actor)
        return result

    @app.post("/api/v1/items", status_code=201)
    def create_item(
        body: CreateItemBody,
        request: Request,
        dry_run: bool = False,
        actor: Actor = Depends(require_write_actor),
    ) -> JSONResponse:
        require_resource_access(actor, body.collection_id)
        outcome = execute_command(
            request,
            "items.create",
            {**body.model_dump()},
            dry_run,
            _extract_idempotency_key(request),
        )
        return _mut_response(outcome, 201)

    @app.patch("/api/v1/items/{item_id}")
    def update_item(
        item_id: str,
        body: UpdateItemBody,
        request: Request,
        dry_run: bool = False,
        actor: Actor = Depends(require_write_actor),
    ) -> JSONResponse:
        require_resource_access(actor, body.collection_id)
        outcome = execute_command(
            request,
            "items.update",
            {"item_id": item_id, **body.model_dump()},
            dry_run,
            _extract_idempotency_key(request),
        )
        return _mut_response(outcome, 200)

    # --- Human-reviewed proposals (J2-D) ---

    def require_mutation_actor(request: Request) -> Actor:
        return _resolve_request_actor(request, mutation=True)

    def _submitter_reval(conn: Any, prop: Any, tx_now: float) -> Actor:
        return ref_proposals.revalidate_submitter_on_conn(
            conn, prop, tx_now, role_scopes=ROLE_SCOPES
        )

    @app.get("/api/v1/proposals")
    def list_proposals(
        status: str | None = None,
        limit: int = 50,
        actor: Actor = Depends(require_read_actor),
    ) -> dict[str, Any]:
        return {
            "items": ref_proposals.list_authorized_proposals(
                engine, actor, status=status, limit=limit
            )
        }

    @app.get("/api/v1/proposals/{proposal_id}")
    def get_proposal(
        proposal_id: str,
        actor: Actor = Depends(require_read_actor),
    ) -> dict[str, Any]:
        with engine.connect() as conn:
            rec = proposals_store.get(conn, proposal_id)
        if rec is None:
            raise AppError(404, ErrorCode.NOT_FOUND, "Proposal not found.")
        if not ref_proposals.can_view_proposal(actor, rec):
            raise AppError(403, ErrorCode.FORBIDDEN, "Not authorized to view this proposal.")
        return ref_proposals.format_proposal(rec)

    @app.post("/api/v1/proposals", status_code=202)
    def submit_proposal(
        body: SubmitProposalBody,
        request: Request,
        dry_run: bool = False,
        actor: Actor = Depends(require_write_actor),
    ) -> JSONResponse:
        del actor
        ops = tuple(
            ProposalOperation(
                op_id=op.op_id,
                version=op.version,
                payload=op.payload,
                resource_id=op.resource_id,
                expected_revision=op.expected_revision,
            )
            for op in body.operations
        )
        res = proposal_service.submit(
            ops,
            actor_revalidator=_tx_revalidator(request, mutation=True),
            request_id=_safe_request_id(request),
            rationale=body.rationale,
            idempotency_key=_extract_idempotency_key(request),
            dry_run=dry_run,
        )
        hdrs = {"X-Idempotent-Replay": "true"} if res.get("replayed") else {}
        return JSONResponse(status_code=200 if dry_run else 202, content=res, headers=hdrs)

    @app.post("/api/v1/proposals/{proposal_id}/approve")
    def approve_proposal(
        proposal_id: str,
        body: ReviewProposalBody,
        request: Request,
        actor: Actor = Depends(require_mutation_actor),
    ) -> dict[str, Any]:
        require_human_actor(actor)
        require_scopes(
            actor,
            (
                "proposals:review",
                "search:maintain",
            ),
        )
        handler = app_registry.get("proposals.approve").lifecycle_handler
        assert handler is not None
        res: dict[str, Any] = handler(
            proposal_service,
            proposal_id,
            reviewer_revalidator=_tx_revalidator(request, mutation=True),
            submitter_revalidator=_submitter_reval,
            request_id=_safe_request_id(request),
            rationale=body.rationale,
        )
        return res

    @app.post("/api/v1/proposals/{proposal_id}/reject")
    def reject_proposal(
        proposal_id: str,
        body: ReviewProposalBody,
        request: Request,
        actor: Actor = Depends(require_mutation_actor),
    ) -> dict[str, Any]:
        require_human_actor(actor)
        require_scopes(
            actor,
            (
                "proposals:review",
                "search:maintain",
            ),
        )
        return proposal_service.reject(
            proposal_id,
            reviewer_revalidator=_tx_revalidator(request, mutation=True),
            request_id=_safe_request_id(request),
            rationale=body.rationale,
        )

    @app.post("/api/v1/proposals/{proposal_id}/withdraw")
    def withdraw_proposal(
        proposal_id: str,
        body: ReviewProposalBody,
        request: Request,
        actor: Actor = Depends(require_mutation_actor),
    ) -> dict[str, Any]:
        del actor
        return proposal_service.withdraw(
            proposal_id,
            actor_revalidator=_tx_revalidator(request, mutation=True),
            request_id=_safe_request_id(request),
            rationale=body.rationale,
        )

    assets = Assets(resolved_dir)
    upload_slots = BoundedSemaphore(2)

    @app.post("/api/v1/collections/{collection_id}/images", status_code=201)
    async def attach_image(
        collection_id: str, request: Request, actor: Actor = Depends(require_write_actor)
    ) -> JSONResponse:
        require_human_actor(actor)
        require_resource_access(actor, collection_id)
        if not upload_slots.acquire(blocking=False):
            raise rate_limited(1)
        try:
            try:
                with fail_after(30):
                    body = await read_bounded_body(request.receive, MAX_UPLOAD)
                variants = await run_in_threadpool(normalize, [body])
            except TimeoutError as exc:
                raise AppError(408, ErrorCode.VALIDATION_FAILED, "Upload timed out") from exc
            except BodyTooLarge as exc:
                raise AppError(413, ErrorCode.REQUEST_TOO_LARGE, "Image too large") from exc
            except ValueError as exc:
                raise AppError(422, ErrorCode.VALIDATION_FAILED, "Invalid image") from exc
            outcome = await run_in_threadpool(
                pipeline.run,
                AttachImage(collection_id, variants, assets),
                actor_revalidator=_tx_revalidator(request, mutation=True),
                request_id=_safe_request_id(request),
                options=MutationOptions(idempotency_key=_extract_idempotency_key(request)),
            )
            return _mut_response(outcome, 201)
        finally:
            upload_slots.release()

    @app.get("/api/v1/images/{ref}/{variant}")
    def image(ref: str, variant: str, actor: Actor = Depends(require_read_actor)) -> Response:
        try:
            with engine.connect() as conn:
                content, _ = assets.resolve(conn, actor, ref, variant)
        except FileNotFoundError as exc:
            raise AppError(404, ErrorCode.NOT_FOUND, "Image unavailable") from exc
        return Response(
            content, media_type="image/webp", headers={"X-Content-Type-Options": "nosniff"}
        )

    if enable_mcp is None:
        enable_mcp = os.getenv("JOINERY_ENABLE_MCP", "").lower() == "true"
    if enable_mcp:
        from joinery.mcp import ToolEndpoint
        from starlette.routing import Route

        def authenticate_mcp(request: Request) -> Actor:
            if "origin" in request.headers:
                _require_same_origin(request)
            if "cookie" in request.headers or "authorization" not in request.headers:
                raise AppError(401, ErrorCode.UNAUTHENTICATED, "Bearer required.")
            return _resolve_request_actor(request, mutation=False)

        app.router.routes.append(
            Route("/mcp", ToolEndpoint(app_registry, engine, authenticate_mcp, execute_command))
        )
    return app
