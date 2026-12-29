import asyncio
import socket
from threading import Thread
from time import sleep

import pytest
import uvicorn
from fastapi.testclient import TestClient
from joinery.cli import request_tool
from test_j3b_final_acceptance import DEV_COOKIE, ORIGIN, _claim, create_app


def test_disabled(tmp_path):
    with TestClient(create_app(tmp_path, cookie_config=DEV_COOKIE)) as client:
        assert client.post("/mcp").status_code == 404


def test_mcp(tmp_path):
    app = create_app(tmp_path, cookie_config=DEV_COOKIE, enable_mcp=True)
    with TestClient(app) as owner, socket.socket() as sock:
        headers = {"Origin": ORIGIN, "X-CSRF-Token": _claim(owner, tmp_path)}

        def post(path, data):
            r = owner.post("/api/v1/" + path, headers=headers, json=data)
            r.raise_for_status()
            return r.json()

        cid = post("collections", {"title": "Allowed"})["id"]
        other = post("collections", {"title": "Hidden"})["id"]
        aid = post(
            "agents",
            {"name": "Test", "scopes": ["items:read", "items:write"], "resource_grants": [cid]},
        )["id"]
        path = f"agents/{aid}/credentials"
        cred = post(path, {})
        token = cred["token"]
        auth = {"Authorization": f"Bearer {token}"}
        ac = TestClient(app)
        for client, h, status in [
            (owner, {}, 401),
            (owner, auth, 401),
            (ac, {}, 401),
            (ac, {"Host": "evil.invalid"}, 400),
            (ac, {**auth, "Origin": "https://evil.invalid"}, 403),
        ]:
            r = client.post("/mcp", headers=h)
            assert r.status_code == status and r.headers["Cache-Control"] == "no-store"
        assert ac.post("/mcp", headers=auth, content=b"x" * 16385).status_code == 413
        assert ac.post("/mcp?access_token=fake", headers=auth).status_code == 401
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/mcp"
        server = uvicorn.Server(
            uvicorn.Config(app, lifespan="off", proxy_headers=False, access_log=False)
        )
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                sleep(0.05)
            assert server.started

            def call(tool=None, **args):
                return asyncio.run(request_tool(url, token, tool, args))

            readonly = post(path, {"scopes": ["items:read"]})["token"]
            catalog = asyncio.run(request_tool(url, readonly))
            assert {t["name"] for t in catalog["tools"]} == {
                "items.list",
                "collections.list",
                "search.query",
            }
            assert asyncio.run(
                request_tool(url, readonly, "items.create", {"name": "No", "collection_id": cid})
            )["isError"]
            assert "secret-field" not in str(call("search.query", **{"secret-field": True}))
            assert call("items.create", collection_id=cid, name="Transient", dry_run=True)[
                "structuredContent"
            ]["dry_run"]
            assert not call("items.list")["structuredContent"]["items"]
            names = {t["name"] for t in call()["tools"]}
            assert names == {
                "collections.list",
                "items.list",
                "items.create",
                "items.update",
                "collections.update",
                "search.query",
            }
            assert call("proposals.approve")["isError"]
            assert call("items.create", collection_id=other, name="blocked")["isError"]
            assert call("search.query", q="Hidden")["structuredContent"]["items"] == []
            assert (
                call("items.create", collection_id=cid, name="Visible")["structuredContent"][
                    "result"
                ]["name"]
                == "Visible"
            )
            assert call("search.query", q="Visible")["structuredContent"]["items"]
            change = call(
                "collections.update", collection_id=cid, title="Accepted", expected_revision=1
            )["structuredContent"]
            assert change["review_required"]
            post(f"proposals/{change['result']['proposal_id']}/approve", {})
            assert call("search.query", q="Accepted")["structuredContent"]["items"]
            post(f"{path}/{cred['credential_id']}/revoke", {})
            assert ac.post("/mcp", headers=auth).status_code == 401
            with pytest.raises(Exception):
                call()
        finally:
            server.should_exit = True
            thread.join(5)


def test_openapi(tmp_path):
    import json
    from pathlib import Path

    snapshot = Path(__file__).parents[1] / "docs/api/reference.json"
    assert create_app(tmp_path).openapi() == json.loads(snapshot.read_text())


def test_delayed_body_cannot_reuse_revoked_grant(tmp_path):
    import json

    app = create_app(tmp_path, cookie_config=DEV_COOKIE, enable_mcp=True)
    with TestClient(app) as owner:
        headers = {"Origin": ORIGIN, "X-CSRF-Token": _claim(owner, tmp_path)}

        def post(path, data):
            response = owner.post("/api/v1/" + path, headers=headers, json=data)
            response.raise_for_status()
            return response.json()

        cid = post("collections", {"title": "Private"})["id"]
        aid = post(
            "agents", {"name": "Delayed", "scopes": ["items:read"], "resource_grants": [cid]}
        )["id"]
        path = f"agents/{aid}/credentials"
        cred = post(path, {})
        bearer = ("Bearer " + cred["token"]).encode()
        endpoint = next(r.app for r in app.routes if getattr(r, "path", None) == "/mcp")
        scope = dict(
            type="http",
            method="POST",
            path="/mcp",
            scheme="http",
            client=("127.0.0.1", 4444),
            query_string=b"",
            headers=[
                (b"authorization", bearer),
                (b"content-type", b"application/json"),
                (b"accept", b"application/json, text/event-stream"),
            ],
        )
        messages = []
        payload = json.dumps(
            dict(
                jsonrpc="2.0",
                id=1,
                method="tools/call",
                params={"name": "collections.list", "arguments": {}},
            )
        ).encode()
        chunks = iter([payload[:1], payload[1:]])

        async def receive():
            chunk = next(chunks, None)
            if chunk is None:
                return {"type": "http.disconnect"}
            if len(chunk) > 1:
                await asyncio.to_thread(post, f"{path}/{cred['credential_id']}/revoke", {})
            return {"type": "http.request", "body": chunk, "more_body": len(chunk) == 1}

        async def send(msg):
            messages.append(msg)

        asyncio.run(endpoint(scope, receive, send))
        assert messages[0]["status"] == 401
        assert b"Private" not in b"".join(m.get("body", b"") for m in messages)
