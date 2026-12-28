"""Reusable bounded ASGI request-body reader (stops buffering at max_bytes)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

__all__ = ["BodyTooLarge", "read_bounded_body", "replay_receive"]

Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]


class BodyTooLarge(Exception):
    """Raised immediately once buffered bytes exceed the configured limit."""


async def read_bounded_body(receive: Receive, max_bytes: int) -> bytes:
    """Read an ASGI HTTP request body incrementally, stopping as soon as max_bytes is exceeded."""
    chunks: list[bytes] = []
    total = 0
    while True:
        message = await receive()
        if message.get("type") != "http.request":
            break
        chunk = bytes(message.get("body", b""))
        total += len(chunk)
        if total > max_bytes:
            raise BodyTooLarge(f"Request body exceeds {max_bytes} bytes")
        if chunk:
            chunks.append(chunk)
        if not message.get("more_body", False):
            break
    return b"".join(chunks)


def replay_receive(body: bytes) -> Receive:
    """Return an ASGI receive callable that replays an already-read bounded body once."""
    sent = False

    async def _receive() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    return _receive
