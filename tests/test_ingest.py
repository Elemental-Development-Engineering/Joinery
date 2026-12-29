import pytest
from joinery import ingest
from joinery.contracts.actor import Actor, ActorKind
from joinery.errors import AppError


def test_explicit_fetch(monkeypatch):
    actor = Actor("agent", ActorKind.AGENT, frozenset({"links:fetch"}))
    url = "https://example.invalid/one"
    monkeypatch.setattr(ingest.socket, "getaddrinfo", lambda *a, **kw: pytest.fail())
    assert ingest.save_link(url) == url
    assert ingest.save_link("http://example.invalid") == "http://example.invalid"
    with pytest.raises(PermissionError):
        ingest.fetch_link_metadata(actor, url)
    with pytest.raises(AppError):
        ingest.fetch_link_metadata(Actor("user", ActorKind.USER), url, enabled=True)
    for bad in ("http://example.invalid", "https://h:888", "https://x@y", "https://x\\y"):
        with pytest.raises(ValueError):
            ingest.fetch_link_metadata(actor, bad, enabled=True)
    for addr in ("127.0.0.1", "169.254.169.254", "10.0.0.3", "::1", "::ffff:127.0.0.1", "fc00::1"):
        monkeypatch.setattr(
            ingest.socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, 0, (addr, 443))]
        )
        with pytest.raises(ValueError):
            ingest.fetch_link_metadata(actor, url, enabled=True)

    class Reply:
        status = 200

        def __init__(self, *a, **kw):
            pass

        def request(self, method, path, headers):
            assert headers == {"Connection": "close"}

        def getresponse(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def close(self):
            pass

        def getheader(self, k, d=None):
            return "http://example.invalid/" if k == "Location" else d

        def read(self, n):
            return b'<meta property="og:title" content="Example"><script>bad()</script>'

    monkeypatch.setattr(ingest, "_Pinned", Reply)
    assert ingest.fetch_link_metadata(actor, url, enabled=True) == {
        "trust": "untrusted",
        "og:title": "Example",
    }
    Reply.status = 301
    with pytest.raises(ValueError):
        ingest.fetch_link_metadata(actor, url, enabled=True)
