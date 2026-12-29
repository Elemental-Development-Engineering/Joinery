from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from joinery.assets import Assets
from joinery.contracts.actor import Actor, ActorKind
from reference_app.worker import AssetWorker
from test_j3b_final_acceptance import DEV_COOKIE, ORIGIN, _claim, create_app


@pytest.fixture
def worker_data(tmp_path):
    app = create_app(tmp_path, cookie_config=DEV_COOKIE)
    with TestClient(app) as owner:
        h = {"Origin": ORIGIN, "X-CSRF-Token": _claim(owner, tmp_path)}

        def post(path, body):
            r = owner.post("/api/v1/" + path, headers=h, json=body)
            r.raise_for_status()
            return r.json()

        cid = post("collections", {"title": "Allowed"})["id"]
        agent = post(
            "agents", {"name": "test", "scopes": ["items:read"], "resource_grants": [cid]}
        )["id"]
        path = f"agents/{agent}/credentials"
        cred = post(path, {})["credential_id"]
        actor = Actor(agent, ActorKind.AGENT, frozenset({"items:read"}), credential_id=cred)
        worker = AssetWorker(app.state.engine, tmp_path)
        with worker.queue.engine.begin() as c:
            ref = worker.assets.attach(c, cid, {"master": b"test"}, "test")
            worker.submit(c, actor, cid, ref)
        yield worker, post, f"{path}/{cred}"


def test_competing_workers(worker_data):
    worker, _, _ = worker_data
    barrier = Barrier(4)

    def compete(_):
        barrier.wait()
        return worker.tick()

    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(compete, range(4))) == [False, False, False, True]
    with worker.queue.engine.connect() as c:
        assert c.exec_driver_sql("SELECT status,attempt FROM joinery_jobs").one() == ("done", 1)


@pytest.mark.parametrize("action", ["rotate", "revoke", "disable", "restrict", "expire"])
def test_worker_authority(worker_data, action, monkeypatch):
    worker, post, path = worker_data
    original = Assets.read

    def read(store, digest):
        data = original(store, digest)
        if action in {"rotate", "revoke"}:
            post(path + "/" + action, {})
        else:
            with worker.queue.engine.begin() as c:
                c.exec_driver_sql(
                    {
                        "disable": "UPDATE users SET disabled=1",
                        "restrict": "UPDATE users SET resource_grants_json='[]'",
                        "expire": "UPDATE agent_credentials SET expires_at=0",
                    }[action]
                )
        return data

    monkeypatch.setattr(Assets, "read", read)
    assert not worker.tick()
    with worker.queue.engine.connect() as c:
        assert c.exec_driver_sql("SELECT status FROM joinery_jobs").scalar() == "cancelled"


def test_revoked_before_claim(worker_data, monkeypatch):
    worker, post, path = worker_data
    post(path + "/revoke", {})
    monkeypatch.setattr(Assets, "read", lambda *a: pytest.fail())
    assert not worker.tick()


def test_lease_not_transferable(worker_data):
    worker, _, _ = worker_data
    job = worker.queue.claim()
    assert not worker.queue.complete(replace(job, principal="user:other"), lambda c: pytest.fail())
    assert worker.queue.complete(job, lambda c: None)
