"""History query: cursor pagination, per-row version numbers, permissions, batch writes."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ChangeLog, Interaction
from tests.conftest import (
    ORG_ID,
    READ,
    create_interaction,
    headers,
    history,
    logs_of,
    patch_interaction,
)


def test_history_is_newest_first_with_versions(client: TestClient) -> None:
    created = create_interaction(client, summary="v1")
    patch_interaction(client, created["id"], summary="v2")
    patch_interaction(client, created["id"], next_action="只改下一步")
    patch_interaction(client, created["id"], summary="v3")

    response = history(client, created["id"])

    assert response.status_code == 200
    items = response.json()["items"]
    # Newest first. A row shows the summary version that was in effect when it was
    # written: the v3 edit produced 3, the next_action edit happened at 2, the v2
    # edit produced 2, the creation is version 1.
    assert [item["summary_version"] for item in items] == [3, 2, 2, 1]
    assert [item["action"] for item in items] == ["update", "update", "update", "create"]
    assert "summary" in items[0]["changes"]
    assert "summary" not in items[1]["changes"]


def test_cursor_pagination_walks_the_whole_history(client: TestClient) -> None:
    created = create_interaction(client, summary="v1")
    for text in ("v2", "v3", "v4"):
        patch_interaction(client, created["id"], summary=text)

    first = history(client, created["id"], limit=2)
    assert first.status_code == 200
    body = first.json()
    assert len(body["items"]) == 2
    assert body["next_cursor"] is not None

    second = history(client, created["id"], limit=2, cursor=body["next_cursor"])
    assert second.status_code == 200
    page_two = second.json()
    assert len(page_two["items"]) == 2
    assert page_two["next_cursor"] is None

    sequences = [item["seq"] for item in body["items"] + page_two["items"]]
    assert sequences == sorted(sequences, reverse=True)
    assert len(set(sequences)) == len(sequences) == 4


def test_summary_version_does_not_drift_across_pages(client: TestClient) -> None:
    """A second page must not restart the version count from the current body."""
    created = create_interaction(client, summary="v1")
    for text in ("v2", "v3", "v4", "v5"):
        assert patch_interaction(client, created["id"], summary=text).status_code == 200

    walked: list[tuple[int, int]] = []
    cursor = None
    while True:
        params: dict[str, object] = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        page = history(client, created["id"], **params).json()
        walked += [(item["seq"], item["summary_version"]) for item in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break

    # Five rows: creation (v1) plus four summary edits (v2..v5).
    assert [version for _, version in walked] == [5, 4, 3, 2, 1]
    assert [seq for seq, _ in walked] == sorted((seq for seq, _ in walked), reverse=True)


def test_a_cursor_below_the_first_sequence_number_is_refused(client: TestClient) -> None:
    created = create_interaction(client)

    for bad in ("-1", "0"):
        response = history(client, created["id"], cursor=bad)
        assert response.status_code == 422, bad
        assert response.json()["error"]["code"] == "CRM_HISTORY_CURSOR_INVALID"


def test_limit_defaults_to_twenty_and_max_is_one_hundred(client: TestClient) -> None:
    created = create_interaction(client)

    default = history(client, created["id"])
    assert default.status_code == 200
    assert default.json()["limit"] == 20

    too_large = history(client, created["id"], limit=101)
    assert too_large.status_code == 422
    assert too_large.json()["error"]["code"] == "CRM_HISTORY_LIMIT_OUT_OF_RANGE"

    zero = history(client, created["id"], limit=0)
    assert zero.status_code == 422


def test_a_bad_cursor_is_refused(client: TestClient) -> None:
    created = create_interaction(client)

    response = history(client, created["id"], cursor="not-a-cursor")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "CRM_HISTORY_CURSOR_INVALID"


def test_history_needs_the_read_permission(client: TestClient) -> None:
    created = create_interaction(client)

    response = client.get(
        f"/api/crm/interactions/{created['id']}/history", headers=headers()
    )

    assert response.status_code == 403
    assert response.json()["error"]["details"]["required_permission"] == "crm.interaction.read"


def test_history_is_tenant_scoped(client: TestClient) -> None:
    created = create_interaction(client)

    response = client.get(
        f"/api/crm/interactions/{created['id']}/history",
        headers=headers(permissions=READ, org_id=uuid.UUID("99999999-9999-4999-8999-999999999999")),
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_INTERACTION_NOT_FOUND"


def test_batch_write_logs_every_row_as_service_create(client: TestClient, session: Session) -> None:
    items = {
        "items": [
            {"occurred_at": "2026-12-11T02:00:00+00:00", "type": "call", "summary": "批量导入一"},
            {"occurred_at": "2026-12-11T03:00:00+00:00", "type": "call", "summary": "批量导入二"},
            {"occurred_at": "2026-12-11T04:00:00+00:00", "type": "call", "summary": "批量导入三"},
        ]
    }

    response = client.post("/api/crm/interactions/batch", json=items, headers=headers())

    assert response.status_code == 201, response.text
    body = response.json()
    assert len(body["created"]) == 3
    operation_id = uuid.UUID(body["operation_id"])
    for created in body["created"]:
        logs = logs_of(session, uuid.UUID(created["id"]))
        assert len(logs) == 1
        assert logs[0].action == "create"
        assert logs[0].actor_type == "service"
        assert logs[0].operation_id == operation_id


def test_a_batch_with_one_bad_item_writes_nothing(client: TestClient, session: Session) -> None:
    items = {
        "items": [
            {"occurred_at": "2026-12-11T02:00:00+00:00", "type": "call", "summary": "好的"},
            {"occurred_at": "not-a-date", "type": "call", "summary": "坏的"},
        ]
    }

    response = client.post("/api/crm/interactions/batch", json=items, headers=headers())

    assert response.status_code == 422
    session.expire_all()
    assert session.execute(select(func.count()).select_from(Interaction)).scalar_one() == 0
    assert session.execute(select(func.count()).select_from(ChangeLog)).scalar_one() == 0


def test_batch_rejects_an_empty_list(client: TestClient) -> None:
    response = client.post("/api/crm/interactions/batch", json={"items": []}, headers=headers())

    assert response.status_code == 422


def test_history_rows_belong_to_the_calling_tenant(client: TestClient, session: Session) -> None:
    created = create_interaction(client)

    logs = logs_of(session, uuid.UUID(created["id"]))
    assert {log.org_id for log in logs} == {ORG_ID}
