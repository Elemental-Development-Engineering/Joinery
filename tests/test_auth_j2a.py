from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from joinery.auth import (
    HostPolicy,
    SessionCookieConfig,
    SetupCode,
    SlidingWindowLimiter,
    effective_host_and_scheme,
    hash_password,
    origin_matches,
    parse_host_header,
    require_scopes,
    resolve_human_actor,
    verify_password,
)
from joinery.errors import AppError
from sqlalchemy import text

REF_SRC = Path(__file__).resolve().parent.parent / "examples" / "reference-app" / "src"
if str(REF_SRC) not in sys.path:
    sys.path.insert(0, str(REF_SRC))

from reference_app import auth as ref_auth  # noqa: E402
from reference_app.app import ROLE_SCOPES, create_app  # noqa: E402

ORIGIN = "http://testserver"
DEV_COOKIE = SessionCookieConfig(
    name="reference_app_session", secure=False, allow_insecure_http=True
)


def _claim(client: TestClient, data_dir: Path) -> str:
    code = (data_dir / "locks" / "setup-code.txt").read_text(encoding="ascii").strip()
    r = client.post(
        "/api/v1/setup",
        headers={"Origin": ORIGIN},
        json={
            "setup_code": code,
            "username": "owner",
            "display_name": "Site Owner",
            "password": "correct-horse-battery",
        },
    )
    assert r.status_code == 201, r.text
    return str(r.json()["csrf_token"])


def test_argon2id_hashing_and_verification() -> None:
    pw = "a-very-strong-password-123"
    h = hash_password(pw)
    assert h.startswith("$argon2id$")
    assert verify_password(h, pw).ok
    assert not verify_password(h, "wrong-password").ok
    assert not verify_password("not-a-hash", pw).ok


def test_cookie_config_requires_explicit_insecure_opt_in() -> None:
    assert SessionCookieConfig().secure is True
    with pytest.raises(ValueError, match="allow_insecure_http"):
        SessionCookieConfig(secure=False)
    with pytest.raises(ValueError, match="SameSite=None"):
        SessionCookieConfig(secure=False, allow_insecure_http=True, samesite="none")
    cfg = SessionCookieConfig(name="custom_app_sid", secure=True)
    assert cfg.name == "custom_app_sid"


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


def test_strict_host_origin_and_trusted_proxy_parsing() -> None:
    assert parse_host_header("app.example:443") == ("app.example", 443)
    assert parse_host_header("[::1]:8080") == ("[::1]", 8080)
    for bad in (
        "",
        "evil.example:0",
        "evil.example:99999",
        "evil.example:abc",
        "[invalid-v6]:8080",
        "a.example@b.example",
        "a.example/path",
        "a.example,b.example",
    ):
        assert parse_host_header(bad) is None

    policy = HostPolicy(
        allowed_hosts=frozenset({"app.example", "localhost"}),
        trusted_proxies=frozenset({"10.0.0.1"}),
    )
    assert policy.host_allowed("app.example:443")
    assert not policy.host_allowed("evil.example")

    h, s = effective_host_and_scheme(
        {"host": "localhost", "x-forwarded-host": "evil.example", "x-forwarded-proto": "https"},
        client_ip="203.0.113.5",
        default_scheme="http",
        trusted_proxies=policy.trusted_proxies,
    )
    assert (h, s) == ("localhost", "http")

    h2, s2 = effective_host_and_scheme(
        {"host": "localhost", "x-forwarded-host": "app.example", "x-forwarded-proto": "https"},
        client_ip="10.0.0.1",
        default_scheme="http",
        trusted_proxies=policy.trusted_proxies,
    )
    assert (h2, s2) == ("app.example", "https")
    assert origin_matches("https://app.example", "app.example", "https")
    assert not origin_matches("http://app.example", "app.example", "https")
    assert not origin_matches("https://user@app.example", "app.example", "https")


def test_actor_resolution_and_viewer_denied_writes() -> None:
    owner = resolve_human_actor(user_id="u1", role="owner", disabled=False, role_scopes=ROLE_SCOPES)
    require_scopes(owner, ("items:read", "items:write"))

    viewer = resolve_human_actor(
        user_id="u2", role="viewer", disabled=False, role_scopes=ROLE_SCOPES
    )
    require_scopes(viewer, ("items:read",))
    with pytest.raises(AppError) as exc:
        require_scopes(viewer, ("items:write",))
    assert exc.value.status == 403
    assert exc.value.code == "INSUFFICIENT_SCOPE"

    with pytest.raises(AppError):
        resolve_human_actor(user_id="u3", role="owner", disabled=True, role_scopes=ROLE_SCOPES)
    with pytest.raises(AppError):
        resolve_human_actor(
            user_id="u4", role="unknown_role", disabled=False, role_scopes=ROLE_SCOPES
        )


def test_redaction_cache_control_oversized_and_stale_handoff(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, cookie_config=DEV_COOKIE, global_auth_limit=3)
    with TestClient(app) as client:
        secret = "SUPER_SECRET_SENTINEL_12345"
        r = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": secret, "extra_secret": secret},
        )
        assert r.status_code == 422
        assert secret not in r.text
        assert r.headers.get("cache-control") == "no-store"

        # Secret placed in unexpected JSON field NAME must also be redacted.
        key_secret = "KEY_SECRET_SENTINEL_99999"
        rk = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "pw", key_secret: "v"},
        )
        assert rk.status_code == 422
        assert key_secret not in rk.text
        assert "<redacted>" in rk.text

        # Oversized body rejected before parsing / hashing.
        big = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN, "Content-Type": "application/json"},
            content=b"{" + b"a" * 9000 + b"}",
        )
        assert big.status_code == 413
        assert big.headers.get("cache-control") == "no-store"

        # Claim owner, then plant a stale setup-code.txt and verify restart cleans it.
        _claim(client, data_dir)
        # Global limit of 3 should trigger 429 on further login calls.
        rl = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "wrong-password-123"},
        )
        rl2 = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "wrong-password-123"},
        )
        rl3 = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "wrong-password-123"},
        )
        assert 429 in (rl.status_code, rl2.status_code, rl3.status_code)

    stale = data_dir / "locks" / "setup-code.txt"
    stale.write_text("STALE-CODE-0000\n", encoding="ascii")
    app2 = create_app(data_dir, cookie_config=DEV_COOKIE)
    with TestClient(app2):
        assert not stale.exists()


def test_owner_claim_concurrent_login_csrf_expiry_logout_fixation(tmp_path: Path) -> None:
    wall = [1_700_000_000.0]
    mono = [100.0]
    data_dir = tmp_path / "data"
    app = create_app(
        data_dir,
        cookie_config=DEV_COOKIE,
        clock=lambda: wall[0],
        mono_clock=lambda: mono[0],
        login_limit=5,
    )
    with TestClient(app) as client:
        code = (data_dir / "locks" / "setup-code.txt").read_text(encoding="ascii").strip()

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

        with app.state.engine.connect() as conn:
            pw_hash = conn.execute(text("SELECT password_hash FROM users")).scalar()
        assert str(pw_hash).startswith("$argon2id$")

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

        old_cookie = client.cookies.get("reference_app_session")
        r_login = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "correct-horse-battery"},
        )
        assert r_login.status_code == 200
        assert "httponly" in r_login.headers.get("set-cookie", "").lower()
        new_cookie = r_login.cookies.get("reference_app_session")
        csrf = r_login.json()["csrf_token"]
        assert new_cookie != old_cookie

        # Old cookie rejected (fixation prevention) without nested lifespan/lock.
        client.cookies.clear()  # Replace the domain-scoped httpx2 cookie, avoid duplicate names.
        client.cookies.set("reference_app_session", old_cookie or "")
        assert client.get("/api/v1/auth/me").status_code == 401
        client.cookies.clear()  # Replace the domain-scoped httpx2 cookie, avoid duplicate names.
        client.cookies.set("reference_app_session", new_cookie or "")

        # Malformed session cookie rejected cleanly.
        client.cookies.clear()  # Replace the domain-scoped httpx2 cookie, avoid duplicate names.
        client.cookies.set("reference_app_session", "bad!!cookie")
        assert client.get("/api/v1/collections").status_code == 401
        client.cookies.clear()  # Replace the domain-scoped httpx2 cookie, avoid duplicate names.
        client.cookies.set("reference_app_session", new_cookie or "")

        # Missing CSRF / untrusted Origin / untrusted Host denied.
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
        assert client.get("/healthz", headers={"Host": "evil.example"}).status_code == 400

        # Authorized mutation succeeds.
        assert (
            client.post(
                "/api/v1/collections",
                headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
                json={"title": "Books"},
            ).status_code
            == 201
        )

        # Logout revokes session server-side, then purge removes revoked row.
        assert (
            client.post(
                "/api/v1/auth/logout",
                headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
            ).status_code
            == 200
        )
        # Revoked session cannot be replayed after logout.
        client.cookies.clear()  # Replace the domain-scoped httpx2 cookie, avoid duplicate names.
        client.cookies.set("reference_app_session", new_cookie or "")
        assert client.get("/api/v1/collections").status_code == 401
        purged = ref_auth.purge_expired_or_revoked_sessions(app.state.engine, now=wall[0])
        assert purged >= 1

        # Reused setup code rejected on already-claimed instance.
        reused = client.post(
            "/api/v1/setup",
            headers={"Origin": ORIGIN},
            json={
                "setup_code": code,
                "username": "owner2",
                "display_name": "Owner2",
                "password": "correct-horse-battery",
            },
        )
        assert reused.status_code == 409

        # Session expiration enforced via clock advance.
        r_exp = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "correct-horse-battery"},
        )
        assert r_exp.status_code == 200
        wall[0] += 8 * 24 * 3600.0
        assert client.get("/api/v1/collections").status_code == 401

        # Viewer role can read but cannot write.
        with app.state.engine.begin() as conn:
            conn.execute(text("UPDATE users SET role = \x27viewer\x27"))
        r_v = client.post(
            "/api/v1/auth/login",
            headers={"Origin": ORIGIN},
            json={"username": "owner", "password": "correct-horse-battery"},
        )
        assert r_v.status_code == 200
        client.cookies.clear()  # Replace the domain-scoped httpx2 cookie, avoid duplicate names.
        client.cookies.set("reference_app_session", r_v.cookies.get("reference_app_session", ""))
        v_csrf = r_v.json()["csrf_token"]
        assert client.get("/api/v1/collections").status_code == 200
        w_denied = client.post(
            "/api/v1/collections",
            headers={"Origin": ORIGIN, "X-CSRF-Token": v_csrf},
            json={"title": "Forbidden"},
        )
        assert w_denied.status_code == 403
        assert w_denied.json()["error"]["code"] == "INSUFFICIENT_SCOPE"
