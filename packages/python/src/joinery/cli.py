"""Thin SDK client. Read one JSON argument object from stdin for calls."""

import argparse
import asyncio
import json
import os
import sys
from typing import Any
from urllib.parse import urlsplit

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def request_tool(
    url: str, token: str, name: str | None = None, arguments: dict[str, Any] | None = None
) -> dict[str, Any]:
    target = urlsplit(url)
    if (
        not target.hostname
        or target.username is not None
        or target.query
        or target.fragment
        or (
            target.scheme != "https"
            and not (
                target.scheme == "http" and target.hostname in {"127.0.0.1", "::1", "localhost"}
            )
        )
    ):
        raise ValueError("Expected HTTPS or loopback")
    async with (
        httpx2.AsyncClient(
            headers={"Authorization": f"Bearer {token}"}, trust_env=False, timeout=15
        ) as http,
        streamable_http_client(url, http_client=http) as (read, write),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        if name is None:
            return (await session.list_tools()).model_dump(
                mode="json", by_alias=True, exclude_none=True
            )
        result = await session.call_tool(name, arguments)
        return result.model_dump(mode="json", by_alias=True, exclude_none=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("tool", nargs="?")
    args = parser.parse_args()
    try:
        data = json.loads(sys.stdin.buffer.read(16385)) if args.tool else None
        result = asyncio.run(request_tool(args.url, os.environ["JOINERY_TOKEN"], args.tool, data))
    except Exception:
        print("Joinery request failed", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return int(bool(result.get("isError")))


if __name__ == "__main__":
    sys.exit(main())
