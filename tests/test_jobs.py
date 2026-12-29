import pytest
from joinery.contracts.actor import Actor, ActorKind
from joinery.db.engine import create_db_engine
from joinery.jobs import SCHEMA, Queue


def test_queue(tmp_path):
    e = create_db_engine(tmp_path / "db")
    actor = Actor("owner", ActorKind.USER)
    now = 0
    allowed = True

    def connect():
        return Queue(e, lambda c, j, t: allowed, clock=lambda: now, capacity=1, lease=10)

    q = connect()
    with e.begin() as c:
        c.exec_driver_sql(SCHEMA)
        q.enqueue(c, actor, "collection", "image", {})
        with pytest.raises(OverflowError):
            q.enqueue(c, actor, "collection", "image", {})
    first = q.claim()
    assert not q.claim()
    now = 11
    second = connect().claim()
    assert not q.complete(first, lambda c: pytest.fail())
    assert not q.complete(second, None)
    assert not q.claim()
    now += 5
    third = q.claim()
    assert third.attempt == 3
    allowed = False
    assert not q.complete(third, lambda c: pytest.fail())
    allowed = True
    with e.begin() as c:
        jid = q.enqueue(c, actor, "collection", "image", {})
    job = q.claim()
    with e.begin() as c:
        assert q.cancel(c, jid, actor)
    assert not q.complete(job, lambda c: pytest.fail())
    with e.begin() as c:
        q.enqueue(c, actor, "collection", "image", {})
    assert q.complete(q.claim(), lambda c: c.exec_driver_sql("CREATE TABLE published(id int)"))
    assert not q.claim()
