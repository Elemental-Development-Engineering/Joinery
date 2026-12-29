"""Stateless SDK transport. Mount behind the application's Host/HTTPS policy."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import mcp_types as types
from anyio import fail_after
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Engine
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from joinery.auth.body_limit import BodyTooLarge, read_bounded_body, replay_receive
from joinery.commands import MAX_KEY_LENGTH, MutationOutcome
from joinery.contracts.actor import Actor, ActorKind
from joinery.contracts.registry import ApplicationRegistry
from joinery.errors import AppError

MAX_REQUEST = 16384


class Options(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    dry_run: bool = False
    idempotency_key: str | None = Field(None, min_length=1, max_length=MAX_KEY_LENGTH)


class ToolEndpoint:
    """Each HTTP exchange owns a new actor and SDK server, including discovery."""

    def __init__(
        self,
        registry: ApplicationRegistry,
        engine: Engine,
        authenticate: Callable[[Request], Actor],
        execute: Callable[[Request, str, dict[str, Any], bool, str | None], MutationOutcome],
    ):
        self.registry = registry
        self.engine = engine
        self.authenticate = authenticate
        self.execute = execute

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Never hold a grant while the client can still choose its operation.
        if scope["method"] == "POST":
            try:
                with fail_after(10):
                    body = await read_bounded_body(receive, MAX_REQUEST)
            except BodyTooLarge:
                await JSONResponse({}, 413)(scope, receive, send)
                return
            except TimeoutError:
                await JSONResponse({}, 408)(scope, receive, send)
                return
            receive = replay_receive(body)
        request = Request(scope, receive)
        try:
            actor = await run_in_threadpool(self.authenticate, request)
            if actor.kind != ActorKind.AGENT:
                await JSONResponse({}, 401)(scope, receive, send)
                return
        except AppError as exc:
            await JSONResponse({"error": exc.code}, exc.status)(scope, receive, send)
            return
        specs = {
            s.operation: s
            for s in self.registry.list_specs(include_human_only=False, actor_scopes=actor.scopes)
            if s.version == 1 and (s.command_factory or s.query_handler)
        }

        async def discover(ctx: Any, params: Any) -> types.ListToolsResult:
            tools = []
            for name, spec in specs.items():
                schema = spec.input_model.model_json_schema()
                if spec.command_factory:
                    schema["properties"].update(Options.model_json_schema()["properties"])
                tools.append(
                    types.Tool(
                        name=name,
                        description=spec.description,
                        input_schema=schema,
                        output_schema=spec.output_model.model_json_schema()
                        if spec.read_only
                        else None,
                    )
                )
            return types.ListToolsResult(tools=tools)

        def invoke(params: types.CallToolRequestParams) -> dict[str, Any]:
            spec = specs[params.name]
            args = dict(params.arguments or {})
            if spec.read_only:
                data = spec.input_model.model_validate(args).model_dump()
                assert spec.query_handler
                result = spec.query_handler(self.engine, actor, **data)
                return spec.output_model.model_validate(result).model_dump(mode="json")
            opts = Options.model_validate(
                {k: args.pop(k) for k in Options.model_fields if k in args}
            )
            outcome = self.execute(
                request, spec.operation, args, opts.dry_run, opts.idempotency_key
            )
            return {
                "result": outcome.result,
                "review_required": outcome.review_required,
                "dry_run": outcome.dry_run,
                "replayed": outcome.replayed,
            }

        async def call(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
            try:
                result = await run_in_threadpool(invoke, params)
                encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
                if len(encoded.encode()) <= 65536:
                    return types.CallToolResult(
                        content=[types.TextContent(text=encoded)], structured_content=result
                    )
                error = "OUTPUT_TOO_LARGE"
            except AppError as exc:
                error = str(exc.code)
            except (KeyError, ValidationError):
                error = "INVALID_TOOL_OR_INPUT"
            except Exception:
                error = "INTERNAL_ERROR"
            return types.CallToolResult(content=[types.TextContent(text=error)], is_error=True)

        server = Server("Joinery", on_list_tools=discover, on_call_tool=call)
        manager = StreamableHTTPSessionManager(
            server,
            json_response=True,
            stateless=True,
            max_request_body_size=MAX_REQUEST,
            security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        async with manager.run():
            await manager.handle_request(scope, receive, send)
