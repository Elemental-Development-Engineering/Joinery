"""Disposable packaged reference test. Requires Chromium, Playwright and a local image ID."""

import json
import re
import secrets
import subprocess
import sys
import time
import urllib.request
from playwright.sync_api import sync_playwright

origin = "http://127.0.0.1:18200"
name = "joinery-accept-" + secrets.token_hex(10)
image = sys.argv[1]
assert re.fullmatch("sha256:[0-9a-f]{64}", image)


def docker(*args, stdin=None, code=0):
    proc = subprocess.run(
        ["docker", *args], input=stdin, text=True, capture_output=True, timeout=120
    )
    if proc.returncode != code:
        raise RuntimeError(f"Docker {args[0]} returned {proc.returncode}, expected {code}")
    return proc.stdout.strip()


def ready():
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(180):
        try:
            with client.open(origin + "/readyz", timeout=2) as r:
                if r.status == 200:
                    return
        except OSError:
            time.sleep(0.5)
    raise TimeoutError("Local reference app readiness")


def cli(token, tool=None, body=None, code=0):
    output = docker(
        "exec",
        "-i",
        name,
        "sh",
        "-c",
        'read -r JOINERY_TOKEN && export JOINERY_TOKEN && exec python -m joinery.cli http://127.0.0.1:8080/mcp "$@"',
        "sh",
        *([tool] if tool else []),
        stdin=token + "\n" + json.dumps(body or {}) + "\n",
        code=code,
    )
    return json.loads(output) if code != 2 else None


def exercise():
    ready()
    setup = docker("exec", name, "cat", "/data/locks/setup-code.txt")
    assert docker("exec", name, "stat", "-c", "%a", "/data/locks/setup-code.txt") == "600"
    assert (
        subprocess.run(
            ["sh", "scripts/install-reference.sh", image, name], capture_output=True
        ).returncode
        != 0
    )
    assert (
        subprocess.run(
            [
                "curl",
                "--noproxy",
                "*",
                "-s",
                "-o",
                "/dev/null",
                "-w",
                "%{http_code}",
                "-X",
                "POST",
                origin + "/mcp",
            ],
            capture_output=True,
        ).stdout
        == b"404"
    )
    print(
        "PASS installer, setup permissions, duplicate volume refusal and disabled MCP", flush=True
    )
    docker("rm", "-f", name)
    docker(
        "run",
        "--pull=never",
        "-d",
        "--name",
        name,
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "-v",
        name + ":/data",
        "-p",
        "127.0.0.1:18200:8080",
        "-e",
        "JOINERY_ALLOW_INSECURE_HTTP=true",
        "-e",
        "JOINERY_ENABLE_MCP=true",
        image,
    )
    ready()
    fresh = docker("exec", name, "cat", "/data/locks/setup-code.txt")
    assert setup != fresh
    with sync_playwright() as pw:
        b = pw.chromium.launch(
            executable_path="/usr/bin/chromium",
            headless=True,
            args=[
                "--disable-background-networking",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            ],
        )
        page = b.new_page(service_workers="block")
        page.set_default_timeout(30000)
        external = []

        def guard(route):
            if route.request.url.startswith(origin + "/"):
                route.continue_()
            else:
                external.append(True)
                route.abort()

        page.route("**/*", guard)
        page.goto(origin)
        password = secrets.token_urlsafe(22)
        for key, value in [
            ("code", fresh),
            ("user", "owner"),
            ("name", "Owner"),
            ("pass", password),
        ]:
            page.fill("#setup-" + key, value)
        page.click("#setup-btn")
        page.fill("#col-title", "Initial")
        page.click("#add-col")
        page.locator(".grant-cb").check()
        cid = page.locator(".grant-cb").input_value()
        page.fill("#agent-name", "Acceptance")
        page.check("#scope-write")
        page.click("#add-agent")
        page.get_by_text("Issue token", exact=True).click()
        page.locator("#token-banner").wait_for()
        token = page.inner_text("#token-value")
        page.click("#dismiss-token")
        assert not page.text_content("#token-value")
        tools = {t["name"] for t in cli(token)["tools"]}
        assert "search.query" in tools and "proposals.approve" not in tools
        assert cli(token, "proposals.approve", code=1)["isError"]
        print(
            "PASS browser claim, collection, scoped agent issuance, CLI discovery and denial",
            flush=True,
        )

        def propose(secret, title, revision):
            reply = cli(
                secret,
                "collections.update",
                {"title": title, "collection_id": cid, "expected_revision": revision},
            )
            assert reply["structuredContent"]["review_required"]
            page.click("#refresh-inbox")
            page.locator(".prop-card").filter(has_text=title).get_by_text(
                "Approve", exact=True
            ).wait_for()

        propose(token, "Reviewed", 1)
        assert "Reviewed" not in page.inner_text("#collections")
        page.get_by_text("Approve", exact=True).click()
        page.locator("#collections").get_by_text("Reviewed").wait_for()
        assert cli(token, "search.query", {"q": "Reviewed"})["structuredContent"]["items"]
        propose(token, "Withdrawn authority", 2)
        page.get_by_role("button", name=re.compile("^Rotate ")).click()
        page.locator("#token-banner").wait_for()
        new = page.inner_text("#token-value")
        assert token != new
        cli(token, code=2)
        page.get_by_text("Approve", exact=True).click()
        page.locator("#status").filter(has_text="409").wait_for()
        assert "Withdrawn authority" not in page.inner_text("#collections")
        page.get_by_text("Reject", exact=True).click()
        page.locator(".prop-card").filter(has_text="REJECTED").wait_for()
        assert cli(new, "items.list")["structuredContent"] == {"items": []}
        print(
            "PASS approval, search, rotation, invalidated proposal, rejection and replacement CLI",
            flush=True,
        )
        page.get_by_role("button", name=re.compile("^Revoke ")).click()
        page.get_by_role("button", name=re.compile("^Revoke ")).wait_for(state="detached")
        assert not page.text_content("#token-value")
        cli(new, code=2)
        page.click("#logout-btn")
        page.locator("#login-user").wait_for()
        assert not external
        b.close()
        print("PASS revocation, banner clearing, logout and no external page traffic", flush=True)
    docker("stop", name)
    docker(
        "run",
        "--pull=never",
        "--rm",
        "--network=none",
        "-v",
        name + ":/data",
        image,
        "python",
        "-m",
        "reference_app.operator",
        "doctor",
        "/data",
    )
    print("PASS stopped-volume doctor", flush=True)


subprocess.run(["sh", "scripts/install-reference.sh", image, name], check=True, capture_output=True)
try:
    exercise()
finally:
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    docker("volume", "rm", name)
