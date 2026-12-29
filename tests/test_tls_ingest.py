"""Real TLS, transient certificates and loopback-only transport substitution."""

import io
import socket
import ssl
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest
from joinery.contracts.actor import Actor, ActorKind
from joinery.ingest import fetch_link_metadata, import_remote_image
from PIL import Image

ACTOR = Actor("synthetic", ActorKind.AGENT, frozenset({"links:fetch"}))
URL = "https://media.invalid/"
PIN = "93.184.216.34"


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    root = tmp_path_factory.mktemp("cert")
    cert = root / "cert.pem"
    key = root / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=media.invalid",
            "-addext",
            "subjectAltName=DNS:media.invalid",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    return cert, key


@pytest.fixture
def tls(monkeypatch, certificate):
    cert, key = certificate
    seen = []
    names = []
    requests = []
    data = io.BytesIO()
    Image.new("RGB", (512, 128), "teal").save(data, "PNG")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append((self.path, dict(self.headers)))
            redirects = {
                "/loop": "/loop",
                "/next": "/image",
                "/private": "https://other.invalid/",
                "/down": "http://media.invalid/",
            }
            body = (
                data.getvalue()
                if self.path == "/image"
                else b'<meta property="og:title" content="ok">'
            )
            self.send_response(302 if self.path in redirects else 200)
            if self.path in redirects:
                self.send_header("Location", redirects[self.path])
                self.send_header("Set-Cookie", "untrusted=1")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = HTTPServer(("127.0.0.1", 0), Handler, bind_and_activate=False)
    # Avoid reverse DNS in HTTPServer.server_bind.
    server.socket.bind(("127.0.0.1", 0))
    local = server.socket.getsockname()
    server.server_activate()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    ctx.set_servername_callback(lambda sock, name, context: names.append(name))
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    original = socket.socket.connect

    def route(sock, address):
        assert address == (PIN, 443)
        return original(sock, local)

    def dns(host, port, **kw):
        seen.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PIN, 443))]

    monkeypatch.setattr(socket.socket, "connect", route)
    monkeypatch.setattr(socket, "getaddrinfo", dns)
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:8000")
    try:
        yield seen, names, requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)


def test_pinned_tls_and_sni(tls):
    seen, names, requests = tls
    assert fetch_link_metadata(ACTOR, URL + "info#secret", enabled=True)["og:title"] == "ok"
    assert seen == names == ["media.invalid"]
    assert requests[0][0] == "/info" and requests[0][1]["Host"] == "media.invalid"


def test_certificate_rejected(tls):
    with pytest.raises(ssl.SSLCertVerificationError):
        fetch_link_metadata(ACTOR, "https://wrong.invalid/", enabled=True)
    assert not tls[2]


@pytest.mark.parametrize("path", ["next", "private"])
def test_redirect_rebinding(tls, monkeypatch, path):
    answers = iter([PIN, "127.0.0.1"])
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", (next(answers), 443))]
    )
    with pytest.raises(ValueError, match="Non-public"):
        fetch_link_metadata(ACTOR, URL + path, enabled=True)
    assert len(tls[2]) == 1


def test_mixed_answer(tls, monkeypatch):
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", (ip, 443)) for ip in (PIN, "::1")]
    )
    with pytest.raises(ValueError, match="Non-public"):
        fetch_link_metadata(ACTOR, URL, enabled=True)
    assert not tls[2]


@pytest.mark.parametrize(("path", "count"), [("loop", 4), ("down", 1)])
def test_redirect_policy(tls, path, count):
    with pytest.raises(ValueError):
        fetch_link_metadata(ACTOR, URL + path, enabled=True)
    assert len(tls[2]) == count


def test_remote_image(tls):
    variants = import_remote_image(ACTOR, URL + "next", enabled=True)
    assert set(variants) == {"master", "small-v1", "large-v1"}
    assert Image.open(io.BytesIO(variants["small-v1"])).size == (320, 80)
    assert tls[0] == tls[1] == ["media.invalid", "media.invalid"]
    assert all(
        not {"Cookie", "Authorization", "Proxy-Authorization"}.intersection(h) for _, h in tls[2]
    )
    with pytest.raises(ValueError):
        import_remote_image(ACTOR, URL + "info", enabled=True)
