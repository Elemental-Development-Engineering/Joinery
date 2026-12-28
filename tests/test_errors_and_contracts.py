from joinery.contracts import Actor, ActorKind, PageParams
from joinery.errors import AppError, ErrorCode, FieldError, error_body, validation_failed


def test_error_envelope_shape() -> None:
    err = validation_failed(
        [FieldError(loc=("body", "title"), code="required", message="Title is required")],
        reason="missing_field",
    )
    assert err.status == 422
    assert err.code == ErrorCode.VALIDATION_FAILED
    body = error_body(err.code, err.message, details=err.details, request_id="req-1")
    assert body["error"]["code"] == "VALIDATION_FAILED"
    assert body["error"]["request_id"] == "req-1"
    assert body["error"]["details"]["reason"] == "missing_field"
    assert body["error"]["details"]["errors"][0]["loc"] == ["body", "title"]


def test_app_error_repr() -> None:
    err = AppError(403, ErrorCode.FORBIDDEN, "Denied")
    assert "FORBIDDEN" in repr(err)


def test_actor_and_pagination_contracts() -> None:
    actor = Actor(id="u1", kind=ActorKind.AGENT, scopes=frozenset({"items:read"}), sponsor_id="h1")
    assert actor.has_scope("items:read")
    assert not actor.has_scope("items:write")
    page = PageParams(limit=25, offset=0)
    assert page.limit == 25
