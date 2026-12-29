from __future__ import annotations

import asyncio
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from joinery.auth import (
    BodyTooLarge,
    HostPolicy,
    SessionCookieConfig,
    origin_matches,
    parse_host_header,
    read_bounded_body,
)

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))


def test_bounded_body_stops_consuming_stream_early() -> None:
    consumed = {"n": 0}
    chunks = [b"a" * 600 for _ in range(10)]

    async def fake_receive() -> dict[str, object]:
        idx = consumed["n"]
        consumed["n"] += 1
        return {
            "type": "http.request",
            "body": chunks[idx],
            "more_body": idx < len(chunks) - 1,
        }

    with pytest.raises(BodyTooLarge):
        asyncio.run(read_bounded_body(fake_receive, 1024))
    # Must stop on chunk #2 (1200 > 1024), NOT drain all 10 chunks.
    assert consumed["n"] == 2


def test_unicode_digits_and_malformed_ipv6_origin_safe() -> None:
    assert parse_host_header("app.example:\u00b2\u00b2") is None
    assert parse_host_header("[2001:db8::1:8080") is None
    assert not origin_matches("http://[invalid-ipv6", "localhost", "http")
    assert not origin_matches("https://localhost:notaport", "localhost", "https")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_uvicorn_proxy_trust_and_secure_profile_enforcement(tmp_path: Path) -> None:
    port = _free_port()
    data_dir = tmp_path / "secure_data"
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "PYTHONPATH": str(REF_SRC),
        "JOINERY_DATA_DIR": str(data_dir),
        "JOINERY_ALLOWED_HOSTS": "app.example,localhost,127.0.0.1",
        "JOINERY_TRUSTED_PROXIES": "",
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "reference_app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--workers",
            "1",
            "--no-proxy-headers",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(150):
            try:
                if httpx.get(f"{base}/healthz", timeout=1.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)

        # Health remains accessible on secure profile.
        assert httpx.get(f"{base}/healthz", timeout=10.0).status_code == 200

        # Untrusted forwarded headers cannot spoof https or host.
        r_insecure = httpx.post(
            f"{base}/api/v1/auth/login",
            headers={
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "app.example",
                "Origin": "https://app.example",
            },
            json={"username": "owner", "password": "wrong-password-123"},
            timeout=10.0,
        )
        assert r_insecure.status_code == 403
        assert r_insecure.headers.get("cache-control") == "no-store"

        # Untrusted Host rejected with controlled 400.
        r_bad_host = httpx.get(f"{base}/healthz", headers={"Host": "evil.example"}, timeout=10.0)
        assert r_bad_host.status_code == 400
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_uvicorn_trusted_proxy_profile_accepts_forwarded_https(tmp_path: Path) -> None:
    port = _free_port()
    data_dir = tmp_path / "proxy_data"
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "PYTHONPATH": str(REF_SRC),
        "JOINERY_DATA_DIR": str(data_dir),
        "JOINERY_ALLOWED_HOSTS": "app.example,localhost,127.0.0.1",
        "JOINERY_TRUSTED_PROXIES": "127.0.0.1",
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "reference_app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--workers",
            "1",
            "--no-proxy-headers",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(150):
            try:
                if httpx.get(f"{base}/healthz", timeout=1.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)

        # Trusted proxy forwarding https + allowed host passes scheme check and reaches auth (401).
        r = httpx.post(
            f"{base}/api/v1/auth/login",
            headers={
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "app.example",
                "Origin": "https://app.example",
            },
            json={"username": "owner", "password": "wrong-password-123"},
            timeout=10.0,
        )
        assert r.status_code == 401
        assert r.headers.get("cache-control") == "no-store"
        # Ensure SessionCookieConfig default secure attribute is enforced.
        assert SessionCookieConfig().secure is True
        assert HostPolicy().host_allowed("localhost")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
