"""FastAPI application factory for the Joinery synthetic reference app."""

from __future__ import annotations

import secrets
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import HTMLResponse, JSONResponse
from joinery.contracts.actor import Actor, ActorKind
from joinery.db.engine import WRITE_OPTIONS, create_db_engine
from joinery.db.migrations import apply_migrations, schema_status
from joinery.db.readiness import ReadinessReport, check_database_ready, check_storage_writable
from joinery.errors import AppError, ErrorCode, error_body
from joinery.lock import InstanceLock
from joinery.storage import preflight_data_dir
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from .db import MIGRATIONS

STATIC_INDEX = Path(__file__).resolve().parent.parent.parent / "static" / "index.html"


class CreateCollectionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)


class CreateItemBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    collection_id: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=2000)


def create_app(
    data_dir: Path,
    *,
    api_token: str | None = None,
    acquire_lock: bool = True,
) -> FastAPI:
    """Build a reference app instance bound to ``data_dir``.

    All ``/api/v1/*`` routes fail closed (401 ``UNAUTHENTICATED``) unless the
    caller presents a matching Bearer token configured via ``api_token``.
    No development bypass enables anonymous access.
    """
    preflight_data_dir(data_dir)
    db_path = data_dir / "db" / "reference.sqlite3"
    engine = create_db_engine(db_path)
    lock = InstanceLock(data_dir, holder="reference-app")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if acquire_lock:
            lock.acquire()
        try:
            apply_migrations(engine, MIGRATIONS)
            yield
        finally:
            engine.dispose()
            if acquire_lock:
                lock.release()

    app = FastAPI(title="Joinery Reference App", version="0.1.0.dev0", lifespan=lifespan)
    app.state.engine = engine
    app.state.data_dir = data_dir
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
        if not api_token:
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Authentication required.")
        if not authorization or not authorization.startswith("Bearer "):
            raise AppError(401, ErrorCode.UNAUTHENTICATED, "Missing bearer token.")
        presented = authorization.removeprefix("Bearer ").strip()
        if not secrets.compare_digest(presented, api_token):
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
        storage_ok = check_storage_writable(data_dir / "locks")
        st = schema_status(engine, MIGRATIONS)
        report = ReadinessReport(
            ready=db_ok and storage_ok and st.up_to_date,
            checks={
                "database": "ok" if db_ok else "fail",
                "storage": "ok" if storage_ok else "fail",
                "schema": "ok" if st.up_to_date else "not_ready",
            },
        )
        return JSONResponse(status_code=200 if report.ready else 503, content=report.as_dict())

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(STATIC_INDEX.read_text(encoding="utf-8"))

    @app.get("/api/v1/collections")
    def list_collections(actor: Actor = Depends(require_actor)) -> dict[str, Any]:
        del actor
        with engine.connect() as conn:
            rows = conn.execute(
                text("SELECT id, title, created_at FROM collections ORDER BY created_at, id")
            ).mappings()
            return {"items": [dict(r) for r in rows]}

    @app.post("/api/v1/collections", status_code=201)
    def create_collection(
        body: CreateCollectionBody,
        actor: Actor = Depends(require_actor),
    ) -> dict[str, Any]:
        del actor
        cid = str(uuid.uuid4())
        with engine.connect().execution_options(**WRITE_OPTIONS) as conn:
            with conn.begin():
                conn.execute(
                    text("INSERT INTO collections (id, title) VALUES (:id, :title)"),
                    {"id": cid, "title": body.title},
                )
            row = (
                conn.execute(
                    text("SELECT id, title, created_at FROM collections WHERE id = :id"),
                    {"id": cid},
                )
                .mappings()
                .one()
            )
            return dict(row)

    @app.get("/api/v1/items")
    def list_items(actor: Actor = Depends(require_actor)) -> dict[str, Any]:
        del actor
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, collection_id, name, note, created_at "
                    "FROM items ORDER BY created_at, id"
                )
            ).mappings()
            return {"items": [dict(r) for r in rows]}

    @app.post("/api/v1/items", status_code=201)
    def create_item(
        body: CreateItemBody,
        actor: Actor = Depends(require_actor),
    ) -> dict[str, Any]:
        del actor
        iid = str(uuid.uuid4())
        with engine.connect().execution_options(**WRITE_OPTIONS) as conn:
            with conn.begin():
                exists = conn.execute(
                    text("SELECT 1 FROM collections WHERE id = :id"),
                    {"id": body.collection_id},
                ).first()
                if exists is None:
                    raise AppError(404, ErrorCode.NOT_FOUND, "Collection not found.")
                conn.execute(
                    text(
                        "INSERT INTO items (id, collection_id, name, note) "
                        "VALUES (:id, :cid, :name, :note)"
                    ),
                    {"id": iid, "cid": body.collection_id, "name": body.name, "note": body.note},
                )
            row = (
                conn.execute(
                    text(
                        "SELECT id, collection_id, name, note, created_at FROM items WHERE id = :id"
                    ),
                    {"id": iid},
                )
                .mappings()
                .one()
            )
            return dict(row)

    return app
