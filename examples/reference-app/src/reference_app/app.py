"""FastAPI application factory for the Joinery synthetic reference app."""

from __future__ import annotations

import os
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import HTMLResponse, JSONResponse
from joinery.contracts.actor import Actor, ActorKind
from joinery.db.engine import create_db_engine
from joinery.db.maintenance import assert_no_pending_maintenance, read_maintenance_record
from joinery.db.migrations import SchemaState, schema_status, upgrade_database
from joinery.db.readiness import ReadinessReport, check_database_ready, check_storage_writable
from joinery.errors import AppError, ErrorCode, error_body
from joinery.lock import InstanceLock
from joinery.storage import preflight_data_dir
from pydantic import BaseModel, ConfigDict, Field

from . import commands

_SRC_ROOT = Path(__file__).resolve().parent.parent
APP_ROOT = _SRC_ROOT if (_SRC_ROOT / "migrations").is_dir() else _SRC_ROOT.parent
STATIC_INDEX = Path(os.environ.get("JOINERY_STATIC_DIR", str(APP_ROOT / "static"))) / "index.html"
MIGRATIONS_DIR = Path(os.environ.get("JOINERY_MIGRATIONS_DIR", str(APP_ROOT / "migrations")))


class CreateCollectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)


class CreateItemBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collection_id: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=2000)


def _safe_bearer_match(presented: str, expected: str) -> bool:
    try:
        return secrets.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))
    except UnicodeEncodeError:
        return False


def create_app(
    data_dir: Path | None = None,
    *,
    api_token: str | None = None,
    acquire_lock: bool = True,
    migrations_dir: Path | None = None,
) -> FastAPI:
    """Build a reference app instance bound to ``data_dir``.

    All ``/api/v1/*`` routes fail closed (401 ``UNAUTHENTICATED``) unless the
    caller presents a matching Bearer token configured via ``api_token`` or
    ``JOINERY_REF_TOKEN``.
    """
    resolved_dir = data_dir or Path(os.environ.get("JOINERY_DATA_DIR", "/data"))
    resolved_token = api_token if api_token is not None else os.environ.get("JOINERY_REF_TOKEN")
    resolved_migrations = migrations_dir or MIGRATIONS_DIR

    preflight_data_dir(resolved_dir)
    db_path = resolved_dir / "db" / "reference.sqlite3"
    engine = create_db_engine(db_path)
    lock = InstanceLock(resolved_dir, holder="reference-app")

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
            yield
        finally:
            engine.dispose()
            if acquire_lock:
                lock.release()

    app = FastAPI(title="Joinery Reference App", version="0.1.0.dev0", lifespan=lifespan)
    app.state.engine = engine
    app.state.data_dir = resolved_dir
    app.state.lock = lock

    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content=error_body(
                exc.code,
                exc.message,
                details=exc.details,
                hint=exc.hint,
                request_id=request.headers.get("x-request-id"),
            ),
            headers=exc.headers,
        )

    def require_actor(authorization: str | None = Header(default=None)) -> Actor:
        if not resolved_token:
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Authentication required.")
        if not authorization:
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Missing bearer token.")
        parts = authorization.split(" ")
        if len(parts) != 2 or parts[0] != "Bearer" or not parts[1]:
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Malformed authorization header.")
        if not _safe_bearer_match(parts[1], resolved_token):
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Invalid bearer token.")
        return Actor(
            id="ref-actor",
            kind=ActorKind.USER,
            scopes=frozenset({"items:read", "items:write"}),
        )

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

    @app.get("/api/v1/collections")
    def list_collections(actor: Actor = Depends(require_actor)) -> dict[str, Any]:
        del actor
        return {"items": commands.list_collections(engine)}

    @app.post("/api/v1/collections", status_code=201)
    def create_collection(
        body: CreateCollectionBody,
        actor: Actor = Depends(require_actor),
    ) -> dict[str, Any]:
        del actor
        return commands.create_collection(
            engine, commands.CreateCollectionCommand(title=body.title)
        )

    @app.get("/api/v1/items")
    def list_items(actor: Actor = Depends(require_actor)) -> dict[str, Any]:
        del actor
        return {"items": commands.list_items(engine)}

    @app.post("/api/v1/items", status_code=201)
    def create_item(
        body: CreateItemBody,
        actor: Actor = Depends(require_actor),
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
