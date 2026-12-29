"""Disposable, synthetic 10k reference search benchmark. No live app required."""

import json
import platform
import resource
import statistics
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient
from joinery.auth import SessionCookieConfig
from reference_app.app import create_app

with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    app = create_app(
        root,
        cookie_config=SessionCookieConfig(name="bench", secure=False, allow_insecure_http=True),
    )
    with TestClient(app) as client:
        auth = client.post(
            "/api/v1/setup",
            headers={"Origin": "http://testserver"},
            json={
                "setup_code": (root / "locks/setup-code.txt").read_text().strip(),
                "username": "tester",
                "display_name": "Benchmark",
                "password": "synthetic-private-test",
            },
        )
        auth.raise_for_status()
        with app.state.engine.begin() as c:
            c.exec_driver_sql("INSERT INTO collections(id,title) VALUES ('bench','Benchmark')")
            c.exec_driver_sql(
                "INSERT INTO items(id,collection_id,name) VALUES (?,'bench',?)",
                [(str(i), f"needle {i}") for i in range(10000)],
            )
        rebuild = client.post(
            "/api/v1/search/rebuild",
            headers={"Origin": "http://testserver", "X-CSRF-Token": auth.json()["csrf_token"]},
        )
        rebuild.raise_for_status()
        samples = []
        for _ in range(50):
            start = time.monotonic()
            hits = client.get("/api/v1/search?q=needle")
            samples.append((time.monotonic() - start) * 1000)
            assert hits.status_code == 200 and len(hits.json()["items"]) == 20
        print(
            json.dumps(
                dict(
                    arch=platform.machine(),
                    items=10000,
                    requests=len(samples),
                    p50_ms=statistics.median(samples),
                    p95_ms=statistics.quantiles(samples, n=20)[18],
                    peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                    bytes=sum(p.stat().st_size for p in root.rglob("*") if p.is_file()),
                )
            )
        )
