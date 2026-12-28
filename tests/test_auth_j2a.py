from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient
from joinery.auth import (
    HostPolicy,
    SessionCookieConfig,
    SetupCode,
    SlidingWindowLimiter,
    effective_host_and_scheme,
    hash_password,
    origin_matches,
    verify_password,
)
from sqlalchemy import text

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app.app import create_app  # noqa: E402

ORIGIN = "http://testserver"


def _claim(
    client: TestClient,
    data_dir: Path,
    *,
    username: str = "owner",
    password: str = "correct-horse-battery",
) -> dict[str, str]:
    code = (data_dir / "locks" / "setup-code.txt").read_text(encoding="ascii").strip()
    r = client.post(
        "/api/v1/setup",
        headers={"Origin": ORIGIN},
        json={
            "setup_code": code,
            "username": username,
            "display_name": "Site Owner",
            "password": password,
        },
    )
    assert r.status_code == 201, r.text
    return {"csrf": r.json()["csrf_token"], "cookie": r.cookies["joinery_session"]}


def test_argon2id_hashing_and_verification() -> None:
    pw = "a-very-strong-password-123"
    h = hash_password(pw)
    assert h.startswith("$argon2id$")
    assert verify_password(h, pw).ok
    assert not verify_password(h, "wrong-password").ok
    assert not verify_password("not-a-hash", pw).ok


def test_setup_code_expiry_reuse_and_private_file(tmp_path: Path) -> None:
    now = [100.0]
    handoff = tmp_path / "locks" / "setup-code.txt"
    sc = SetupCode(ttl_seconds=10.0, clock=lambda: now[0], handoff_path=handoff)
    code = sc.issue()
    assert handoff.is_file()
    assert (handoff.stat().st_mode & 0o777) == 0o600
    assert sc.verify(code)
    assert sc.verify(code.lower().replace("-", " "))
    assert not sc.verify("0000-0000-0000")

    now[0] = 111.0
    assert not sc.verify(code)
    sc.discard()
    assert not handoff.exists()


def test_rate_limiter_bounds_and_recovery() -> None:
    now = [0.0]
    lim = SlidingWindowLimiter(2, 60.0, clock=lambda: now[0])
    assert lim.consume("ip1") is None
    assert lim.consume("ip1") is None
    retry = lim.consume("ip1")
    assert retry is not None and retry >= 1
    now[0] = 61.0
    assert lim.consume("ip1") is None


def test_host_origin_and_trusted_proxy_validation() -> None:
    policy = HostPolicy(
        allowed_hosts=frozenset({"app.example", "localhost"}),
        trusted_proxies=frozenset({"10.0.0.1"}),
    )
    assert policy.host_allowed("app.example:443")
    assert not policy.host_allowed("evil.example")
    assert not policy.host_allowed("app.example@evil.example")

    # Untrusted peer cannot spoof forwarded host/proto.
    h, s = effective_host_and_scheme(
        {"host": "localhost", "x-forwarded-host": "evil.example", "x-forwarded-proto": "https"},
        client_ip="203.0.113.5",
        default_scheme="http",
        trusted_proxies=policy.trusted_proxies,
    )
    assert (h, s) == ("localhost", "http")

    # Trusted proxy headers honored.
    h2, s2 = effective_host_and_scheme(
        {"host": "localhost", "x-forwarded-host": "app.example", "x-forwarded-proto": "https"},
        client_ip="10.0.0.1",
        default_scheme="http",
        trusted_proxies=policy.trusted_proxies,
    )
    assert (h2, s2) == ("app.example", "https")
    assert origin_matches("https://app.example", "app.example", "https")
    assert not origin_matches("http://app.example", "app.example", "https")
    assert not origin_matches("https://evil.example", "app.example", "https")


def test_owner_claim_concurrent_login_csrf_expiry_logout_fixation(tmp_path: Path) -> None:
    wall = [1_700_000_000.0]
    mono = [100.0]
    data_dir = tmp_path / "data"
    app = create_app(
        data_dir,
        cookie_config=SessionCookieConfig(secure=False),
        clock=lambda: wall[0],
        mono_clock=lambda: mono[0],
        login_limit=5,
    )
    with TestClient(app) as client:
        assert client.get("/api/v1/setup").json() == {"setup_required": True}
        code = (data_dir / "locks" / "setup-code.txt").read_text(encoding="ascii").strip()

        # Invalid setup code rejected.
        bad = client.post(
            "/api/v1/setup",
            headers={"Origin": ORIGIN},
            json={
                "setup_code": "0000-0000-0000",
                "username": "owner",
                "display_name": "Owner",
                "password": "correct-horse-battery",
            },
        )
        assert bad.status_code == 401

        # Concurrent claim attempts: exactly one succeeds.
        def try_claim(_: int) -> int:
            return client.post(
                "/api/v1/setup",
                headers={"Origin": ORIGIN},
                json={
                    "setup_code": code,
                    "username": "owner",
                    "display_name": "Owner",
                    "password": "correct-horse-battery",
                },
            ).status_code

        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses = sorted(pool.map(try_claim, range(4)))
        assert statuses.count(201) == 1
        assert all(s in (201, 409) for s in statuses)
        assert not (data_dir / "locks" / "setup-code.txt").exists()

        # Password stored as Argon2id PHC string.
        with app.state.engine.connect() as conn:
            pw_hash = conn.execute(text("SELECT password_hash FROM users")).scalar()
        assert str(pw_hash).startswith("$argon2id$")

        # Login with wrong password vs unknown user returns identical generic message.
        r_wrong = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "wrong-password-123"},
        )
        r_unk = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "nobody", "password": "wrong-password-123"},
        )
        assert r_wrong.status_code == 401 and r_unk.status_code == 401
        assert r_wrong.json()["error"]["message"] == r_unk.json()["error"]["message"]

        # Valid login issues fresh session (old cookie revoked: fixation prevention).
        old_cookie = client.cookies.get("joinery_session")
        r_login = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "correct-horse-battery"},
        )
        assert r_login.status_code == 200
        new_cookie = r_login.cookies.get("joinery_session")
        csrf = r_login.json()["csrf_token"]
        assert new_cookie != old_cookie
        assert (
            client.get("/api/v1/auth/me", cookies={"joinery_session": old_cookie or ""}).status_code
            == 401
        )

        # Missing/bad CSRF or untrusted Origin denied on mutations.
        assert (
            client.post(
                "/api/v1/collections",
                headers={"Origin": ORIGIN},
                json={"title": "No CSRF"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/collections",
                headers={"Origin": "https://evil.example", "X-CSRF-Token": csrf},
                json={"title": "Bad Origin"},
            ).status_code
            == 403
        )

        # Authorized mutation succeeds.
        ok_col = client.post(
            "/api/v1/collections",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            json={"title": "Books"},
        )
        assert ok_col.status_code == 201

        # Untrusted Host header denied.
        assert client.get("/healthz", headers={"Host": "evil.example"}).status_code == 400

        # Malformed session cookie returns 401 cleanly.
        assert (
            client.get(
                "/api/v1/collections", cookies={"joinery_session": "bad!!cookie"}
            ).status_code
            == 401
        )

        # Logout revokes session server-side.
        assert (
            client.post(
                "/api/v1/auth/logout",
                headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/api/v1/collections", cookies={"joinery_session": new_cookie or ""}
            ).status_code
            == 401
        )

        # Login again, then expire session via clock advance.
        r_login2 = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "correct-horse-battery"},
        )
        assert r_login2.status_code == 200
        wall[0] += 8 * 24 * 3600.0
        assert client.get("/api/v1/collections").status_code == 401

        # Rate limiting kicks in (login_limit=5).
        codes = [
            client.post(
                "/api/v1/auth/login",
                headers={"Origin": ORIGIN},
                json={"username": "owner", "password": "wrong-password-123"},
            ).status_code
            for _ in range(3)
        ]
        assert 429 in codes
