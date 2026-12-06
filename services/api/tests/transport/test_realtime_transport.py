"""`WS /api/v1/ws` and `GET /api/v1/runs/{run_id}/events` (SSE), over a real connection.

`realtime/ws_router.py` was at 44% after the rest of this suite landed, and the uncovered part
was the whole point of the file: the socket loop, the SSE generator, and the per-frame refusal
path. Neither is reachable from a domain-level test -- a WebSocket needs a handshake and the SSE
generator only runs while a response is being streamed.

Two properties matter more than the plumbing and are asserted here:
  * subscription is authorized PER RUN and re-authorized on every subscribe frame, so holding
    the socket grants nothing;
  * one refused frame does not close the socket, and the client is told which check refused it
    as a CODE -- never the frame back and never a reason sentence.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from factories import make_record
from starlette.websockets import WebSocketDisconnect
from transport_harness import TENANT_A, build_app, edge_headers, make_client, run

from app.core.context import DEFAULT_CORPUS
from app.core.identity import INITIAL_ACL_VERSION
from app.jobs.schemas import Run, RunState
from app.realtime.authorization import RunAccess
from app.realtime.events import AguiEvent, EventType, journal_row

RUN_ID = "run-rt-1"
CORRELATION_ID = "cid-0123456789abcdef"
EMITTED_AT = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def seeded_app(
    *, state: RunState = RunState.RUNNING, review_required: bool = False, **settings: object
) -> object:
    """An app with one run this tenant may read, and one journal event against it.

    `run_access_provider` is overridden, and the reason is worth recording: the wired
    `composition.default_run_access` returns `documents=()` because `runs` cannot yet be joined
    to the documents a run touched, and `realtime.authorization._decide` DENIES on an empty
    document tuple rather than defaulting to allow. That is the correct fail-closed direction,
    but it means that with the provisional adapter every subscribe -- SSE and WebSocket alike --
    is refused `acl_denied`, so the streaming surface cannot be exercised through it at all.
    This override supplies the `AclRecord` the real adapter will supply once the join exists.

    `**settings` reaches `build_app`, so a test can shorten the heartbeat interval or set the
    connection caps without duplicating the rest of the wiring.
    """
    app = build_app(**settings)

    async def provide(context: object, run_id: str) -> RunAccess | None:
        held = await app.state.run_repository.get(
            filters={"tenant_id": str(context.tenant_id), "run_id": run_id}  # type: ignore[attr-defined]
        )
        if held is None:
            return None
        return RunAccess(
            run_id=run_id,
            tenant_id=str(context.tenant_id),  # type: ignore[attr-defined]
            documents=(
                make_record(
                    resource_id="doc-rt-1",
                    corpus_id=DEFAULT_CORPUS,
                    # The wired `AclVersionRegistry` has no row for this tenant, so
                    # `resolve_identity` stamps the context with `INITIAL_ACL_VERSION`.
                    # `policy.acl.evaluate` compares the record's stamp against the
                    # context's and denies on a mismatch, so the record has to carry the
                    # same server-side value -- `factories.make_record` defaults to "7".
                    acl_version=INITIAL_ACL_VERSION,
                ),
            ),
            review_required=held.review_required,
            terminal=held.state in {RunState.COMPLETED, RunState.FAILED, RunState.CANCELLED},
        )

    app.state.run_access_provider = provide
    app.state.run_repository.add(
        TENANT_A, Run(run_id=RUN_ID, state=state, review_required=review_required)
    )
    # `journal_row` is the production builder, so the seeded row has exactly the shape the
    # route reads back -- a hand-written dict here would test the test's idea of the schema.
    run(
        app.state.event_journal.append(
            journal_row(
                AguiEvent(
                    event=EventType.STEP_FINISHED,
                    run_id=RUN_ID,
                    correlation_id=CORRELATION_ID,
                    sequence=1,
                    emitted_at=EMITTED_AT,
                    step_id="analyse",
                ),
                tenant_id=TENANT_A,
            )
        )
    )
    return app


# --- SSE ----------------------------------------------------------------------------------------


def test_the_sse_route_streams_the_journal_from_the_requested_sequence() -> None:
    """The client resumes from `last_sequence` and loses nothing across a reconnect."""
    app = seeded_app()
    client = make_client(app)

    with client.stream(
        "GET", f"/api/v1/runs/{RUN_ID}/events?last_sequence=0", headers=edge_headers()
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        chunk = next(response.iter_text())

    assert "event: step_finished" in chunk
    assert "id: 1" in chunk
    assert '"step_id":"analyse"' in chunk


def test_the_sse_frames_never_carry_the_tenant_id() -> None:
    """The journal row is tenant-scoped; the frame the browser receives must not be."""
    app = seeded_app()

    with make_client(app).stream(
        "GET", f"/api/v1/runs/{RUN_ID}/events", headers=edge_headers()
    ) as response:
        chunk = next(response.iter_text())

    assert TENANT_A not in chunk
    assert "tenant_id" not in chunk


def test_an_unreadable_run_is_404_before_the_stream_opens() -> None:
    """An unauthorized subscribe must not get a 200 with an empty stream."""
    response = make_client(build_app()).get(
        "/api/v1/runs/run-does-not-exist/events", headers=edge_headers()
    )

    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_another_tenants_run_is_the_same_404() -> None:
    """A 403 would confirm the run exists, which across a tenant boundary is the leak."""
    app = seeded_app()
    response = make_client(app).get(
        f"/api/v1/runs/{RUN_ID}/events", headers=edge_headers(user="user-b")
    )

    assert response.status_code == 404


def test_a_negative_last_sequence_is_refused() -> None:
    """`ge=0`: a negative cursor would re-stream the whole journal."""
    app = seeded_app()
    response = make_client(app).get(
        f"/api/v1/runs/{RUN_ID}/events?last_sequence=-1", headers=edge_headers()
    )

    assert response.status_code == 422


def test_a_last_sequence_above_the_safe_integer_limit_is_refused() -> None:
    """The browser must represent a cursor exactly to resume without skipping an event."""
    app = seeded_app()
    response = make_client(app).get(
        "/api/v1/runs/run-rt-1/events?last_sequence=9007199254740992",
        headers=edge_headers(),
    )

    assert response.status_code == 422


# --- WebSocket ----------------------------------------------------------------------------------


def test_a_subscribe_frame_replays_the_journal() -> None:
    """Resume on the socket, same contract as the SSE cursor."""
    app = seeded_app()

    with make_client(app).websocket_connect("/api/v1/ws", headers=edge_headers()) as socket:
        socket.send_json({"type": "subscribe", "run_id": RUN_ID, "last_sequence": 0})
        row = socket.receive_json()

    assert row["run_id"] == RUN_ID
    assert row["event"] == "step_finished"


def test_a_websocket_frame_is_validated_like_an_sse_frame() -> None:
    """Both transports must apply the same `AguiEvent` filter to the same journal row.

    This was a `strict=True` xfail recording a real defect: the subscribe branch did
    `send_json(row)` on the RAW journal row while the SSE generator validated the same row
    through `AguiEvent`, so the socket shipped `tenant_id` to the browser and any column later
    added to `agui_event_journal` would have been streamed unexamined. FIXED on 2026-12-03 --
    `ws_router._event_of(row)` now strips `tenant_id` and revalidates, so the marker XPASSed
    and was deleted with it. The assertions stay: they are the regression guard, and the second
    one is set containment against `AguiEvent.model_fields`, so a new journal column reaching
    the socket fails here rather than shipping.
    """
    app = seeded_app()

    with make_client(app).websocket_connect("/api/v1/ws", headers=edge_headers()) as socket:
        socket.send_json({"type": "subscribe", "run_id": RUN_ID, "last_sequence": 0})
        row = socket.receive_json()

    assert "tenant_id" not in row
    assert set(row) <= set(AguiEvent.model_fields)


def test_a_subscribe_to_another_tenants_run_is_refused_without_closing_the_socket() -> None:
    """Authorization is per run, not per connection: one refusal is not a disconnect."""
    app = seeded_app()

    with make_client(app).websocket_connect(
        "/api/v1/ws", headers=edge_headers(user="user-b")
    ) as socket:
        socket.send_json({"type": "subscribe", "run_id": RUN_ID})
        refusal = socket.receive_json()
        # The socket is still usable afterwards.
        socket.send_json({"type": "subscribe", "run_id": "run-also-missing"})
        second = socket.receive_json()

    assert refusal["type"] == "command_rejected"
    assert refusal["error_code"] == "not_found"
    assert second["type"] == "command_rejected"


def test_a_refusal_carries_a_code_and_never_the_frame_back() -> None:
    """A reason sentence or an echoed frame could carry content."""
    app = seeded_app()
    canary = "CANARY-why-did-this-fail"

    with make_client(app).websocket_connect("/api/v1/ws", headers=edge_headers()) as socket:
        socket.send_json(
            {
                "command": "approve",
                "run_id": RUN_ID,
                "correlation_id": "cid-0123456789abcdef",
                "idempotency_key": "k-1",
                "reason_key": canary,
            }
        )
        refusal = socket.receive_json()

    assert refusal["type"] == "command_rejected"
    assert set(refusal) == {"type", "error_code", "retryable"}
    assert canary not in str(refusal)


def test_an_unknown_frame_shape_is_refused_as_validation_failed() -> None:
    """The socket is not a generic RPC channel."""
    app = seeded_app()

    with make_client(app).websocket_connect("/api/v1/ws", headers=edge_headers()) as socket:
        socket.send_json({"type": "please_run_everything"})
        refusal = socket.receive_json()

    assert refusal["error_code"] == "validation_failed"


def test_an_extra_field_on_a_command_is_refused_not_ignored() -> None:
    """`extra="forbid"`: an unknown field is contract drift or an injection attempt."""
    app = seeded_app()

    with make_client(app).websocket_connect("/api/v1/ws", headers=edge_headers()) as socket:
        socket.send_json(
            {
                "command": "approve",
                "run_id": RUN_ID,
                "correlation_id": "cid-0123456789abcdef",
                "idempotency_key": "k-2",
                "reason_key": "review.ok",
                "tool": "shell",  # a document cannot authorize a tool, and nor can a frame
            }
        )
        refusal = socket.receive_json()

    assert refusal["error_code"] == "validation_failed"


def test_an_upgrade_from_an_untrusted_peer_is_closed_with_1008() -> None:
    """The middleware refuses the upgrade before the handler is reached."""
    client = make_client(build_app(), peer=("203.0.113.9", 4000))
    with (
        pytest.raises(WebSocketDisconnect) as refusal,
        client.websocket_connect("/api/v1/ws", headers=edge_headers()),
    ):
        pass

    assert refusal.value.code == 1008


def test_a_ping_frame_is_answered_with_a_pong() -> None:
    """A `pong`-driven client keeps its own clock fed through the server's control frame."""
    app = seeded_app()

    with make_client(app).websocket_connect("/api/v1/ws", headers=edge_headers()) as socket:
        socket.send_json({"type": "ping"})
        answer = socket.receive_json()

    assert answer == {"type": "pong"}


def test_a_non_json_frame_is_refused_without_closing_the_socket() -> None:
    """A malformed frame is a refusal, not a reason to drop a working connection."""
    app = seeded_app()

    with make_client(app).websocket_connect("/api/v1/ws", headers=edge_headers()) as socket:
        socket.send_text("this is not json")
        refusal = socket.receive_json()
        # Still usable.
        socket.send_json({"type": "ping"})
        answer = socket.receive_json()

    assert refusal == {
        "type": "command_rejected",
        "error_code": "validation_failed",
        "retryable": False,
    }
    assert answer == {"type": "pong"}


def test_a_missing_hub_is_closed_with_1011_rather_than_hanging() -> None:
    """A wiring failure is not a client error; the socket is closed, not left open."""
    app = seeded_app()
    del app.state.realtime_hub  # type: ignore[attr-defined]

    with (
        pytest.raises(WebSocketDisconnect) as refusal,
        make_client(app).websocket_connect("/api/v1/ws", headers=edge_headers()),
    ):
        pass

    assert refusal.value.code == 1011


def test_the_connection_cap_refuses_the_extra_socket_with_a_resumable_code() -> None:
    """`REALTIME_MAX_CONNECTIONS_PER_USER`: the second tab is told to retry, not that it is bad."""
    app = seeded_app(realtime_max_connections_per_user=1)
    client = make_client(app)

    refusal: WebSocketDisconnect | None = None
    with (
        client.websocket_connect("/api/v1/ws", headers=edge_headers()),
        client.websocket_connect("/api/v1/ws", headers=edge_headers()) as second,
    ):
        try:
            # The handshake is accepted before the cap is checked, so the refusal arrives as a
            # close on the first read rather than as a failed upgrade.
            second.receive_json()
        except WebSocketDisconnect as closed:
            refusal = closed

    assert refusal is not None
    assert refusal.code == 1013
    assert refusal.reason == "connection_limit"


def test_the_heartbeat_pings_and_then_closes_an_idle_socket_with_1001() -> None:
    """The ping and the idle close are distinguishable from a network failure by their codes."""
    app = seeded_app(realtime_ping_interval_seconds=1, realtime_idle_timeout_seconds=2)

    with make_client(app).websocket_connect("/api/v1/ws", headers=edge_headers()) as socket:
        assert socket.receive_json() == {"type": "ping"}
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()

    assert closed.value.code == 1001


def test_a_command_on_a_terminal_run_is_refused() -> None:
    """A run that has finished cannot be approved again."""
    app = seeded_app(state=RunState.COMPLETED)

    with make_client(app).websocket_connect("/api/v1/ws", headers=edge_headers()) as socket:
        socket.send_json(
            {
                "command": "approve",
                "run_id": RUN_ID,
                "correlation_id": "cid-0123456789abcdef",
                "idempotency_key": "k-3",
                "reason_key": "review.ok",
            }
        )
        refusal = socket.receive_json()

    assert refusal["type"] == "command_rejected"


def test_the_ws_route_is_not_in_the_openapi_document(app: object) -> None:
    """A WebSocket is not an operation; the document describes HTTP operations."""
    assert "/api/v1/ws" not in app.openapi()["paths"]  # type: ignore[attr-defined]


def test_an_event_journal_that_is_unwired_is_an_internal_error_not_a_silent_empty_stream() -> None:
    """An empty stream and an unwired journal must not look the same to a client."""
    app = seeded_app()
    del app.state.event_journal  # type: ignore[attr-defined]
    response = make_client(app).get(f"/api/v1/runs/{RUN_ID}/events", headers=edge_headers())

    assert response.status_code == 500
    assert response.json()["details"]["reason_code"] == "missing_adapter"
    assert response.json()["details"]["field"] == "event_journal"
