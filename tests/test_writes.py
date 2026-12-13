"""Registered fields, patch envelopes and redaction on the write path."""

from __future__ import annotations

import json
import uuid

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.conftest import (
    READ,
    create_interaction,
    headers,
    logs_of,
    patch_interaction,
    stored,
)


def test_creation_writes_one_history_row(client: TestClient, session: Session) -> None:
    created = create_interaction(client)

    logs = logs_of(session, uuid.UUID(created["id"]))
    assert len(logs) == 1
    assert logs[0].action == "create"
    assert logs[0].actor_type == "user"
    assert logs[0].actor_id == "crm-a"
    # Version 1 is the row itself, so the creation row carries no summary patch.
    assert "summary" not in logs[0].changes


def test_patching_the_summary_stores_a_patch_not_two_texts(
    client: TestClient, session: Session
) -> None:
    created = create_interaction(client, summary="原始纪要")
    response = patch_interaction(client, created["id"], summary="原始纪要，补充了报价范围")

    assert response.status_code == 200
    body = response.json()
    assert body["interaction"]["summary_version"] == 2
    entry = body["changes"]["summary"]
    assert set(entry) == {"patch_to_old", "old_len", "new_len"}
    assert entry["old_len"] == 4
    assert entry["new_len"] == 12
    # The patch text is percent-encoded; what matters is that it is a patch, not the
    # new body, and that replaying it returns the old text.
    assert entry["patch_to_old"].startswith("@@")
    log = logs_of(session, uuid.UUID(created["id"]))[-1]
    assert log.action == "update"
    assert set(log.changes) == {"summary"}
    assert "原始纪要，补充了报价范围" not in json.dumps(log.changes, ensure_ascii=False)


def test_a_next_action_edit_has_no_summary_key(client: TestClient, session: Session) -> None:
    """AC2: 只改 next_action 时 changes 不含 summary 键（测试断言）."""
    created = create_interaction(client)

    response = patch_interaction(client, created["id"], next_action="本周五前发出正式报价")

    assert response.status_code == 200
    body = response.json()
    assert "summary" not in body["changes"]
    assert body["changes"]["next_action"] == {"from": "发送报价", "to": "本周五前发出正式报价"}
    assert body["interaction"]["summary_version"] == 1


def test_a_no_op_patch_writes_no_history_row(client: TestClient, session: Session) -> None:
    created = create_interaction(client)
    before = len(logs_of(session, uuid.UUID(created["id"])))

    response = patch_interaction(client, created["id"], summary="初次拜访，了解场地需求")

    assert response.status_code == 200
    assert response.json()["changes"] == {}
    assert len(logs_of(session, uuid.UUID(created["id"]))) == before


def test_an_unregistered_field_is_refused(client: TestClient) -> None:
    created = create_interaction(client)

    response = client.patch(
        f"/api/crm/interactions/{created['id']}",
        json={"reminder_sent": True},
        headers=headers(),
    )

    assert response.status_code == 422


def test_redaction_happens_before_the_patch_is_written(client: TestClient, session: Session) -> None:
    created = create_interaction(client, summary="原始纪要")
    raw = "客户手机 13800138000，邮箱 buyer@example.com，证件 110101199001011234"
    response = patch_interaction(client, created["id"], summary=raw)

    assert response.status_code == 200
    interaction = stored(session, uuid.UUID(created["id"]))
    assert interaction.summary is not None
    for secret in ("13800138000", "buyer@example.com", "110101199001011234"):
        assert secret not in interaction.summary
        assert secret not in json.dumps(
            [log.changes for log in logs_of(session, uuid.UUID(created["id"]))], ensure_ascii=False
        )
    assert "[REDACTED_PHONE]" in interaction.summary


def test_redacted_history_rebuilds_redacted_versions(client: TestClient) -> None:
    created = create_interaction(client, summary="原始纪要")
    patch_interaction(client, created["id"], summary="联系电话 13800138000 已确认")

    response = client.get(
        f"/api/crm/interactions/{created['id']}/summary",
        params={"version": 2},
        headers=headers(permissions=READ),
    )

    assert response.status_code == 200
    assert "13800138000" not in response.json()["summary"]
    assert "[REDACTED_PHONE]" in response.json()["summary"]


def test_emoji_lengths_are_counted_in_code_points(client: TestClient, session: Session) -> None:
    created = create_interaction(client, summary="开场")
    patch_interaction(client, created["id"], summary="开场🙂结束")

    log = logs_of(session, uuid.UUID(created["id"]))[-1]
    assert log.changes["summary"]["new_len"] == 5  # 开场 + 🙂 + 结束

    rebuild = client.get(
        f"/api/crm/interactions/{created['id']}/summary",
        params={"version": 1},
        headers=headers(permissions=READ),
    )
    assert rebuild.status_code == 200
    assert rebuild.json()["summary"] == "开场"


def test_negative_duration_is_refused(client: TestClient) -> None:
    created = create_interaction(client)

    response = patch_interaction(client, created["id"], duration_minutes=-5)

    assert response.status_code == 422


def test_unknown_interaction_is_404(client: TestClient) -> None:
    response = patch_interaction(client, str(uuid.uuid4()), summary="不存在")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CRM_INTERACTION_NOT_FOUND"


def test_the_change_log_row_belongs_to_the_calling_tenant(client: TestClient, session: Session) -> None:
    created = create_interaction(client)

    from tests.conftest import ORG_ID

    logs = logs_of(session, uuid.UUID(created["id"]))
    assert logs[0].org_id == ORG_ID


def test_a_free_text_next_action_is_redacted_in_the_history(client: TestClient, session: Session) -> None:
    """A phone number typed into next_action must not survive in the change log either."""
    created = create_interaction(client)

    response = patch_interaction(client, created["id"], next_action="明天回电 13800138000 确认")

    assert response.status_code == 200
    interaction = stored(session, uuid.UUID(created["id"]))
    assert interaction.next_action is not None and "13800138000" not in interaction.next_action
    history_json = json.dumps(
        [log.changes for log in logs_of(session, uuid.UUID(created["id"]))], ensure_ascii=False
    )
    assert "13800138000" not in history_json
    assert "[REDACTED_PHONE]" in history_json


def test_one_patch_changing_summary_and_another_field_is_one_history_row(
    client: TestClient, session: Session
) -> None:
    created = create_interaction(client, summary="v1", next_action="发送报价")

    response = patch_interaction(
        client, created["id"], summary="v2", next_action="本周五前发出正式报价"
    )

    assert response.status_code == 200
    body = response.json()
    assert set(body["changes"]) == {"summary", "next_action"}
    assert body["interaction"]["summary_version"] == 2
    # Exactly one new row: one edit is one audit entry, however many fields it touches.
    assert len(logs_of(session, uuid.UUID(created["id"]))) == 2


def test_record_change_accepts_the_published_signature(session: Session) -> None:
    """The enterprise history ticket's signature still works positionally."""
    from app.changelog import record_change
    from app.models import OBJECT_TYPE_INTERACTION
    from tests.conftest import ORG_ID

    session.info["org_id"] = ORG_ID
    interaction_id = uuid.uuid4()
    row = record_change(
        session, OBJECT_TYPE_INTERACTION, interaction_id, "create", {}, {"type": "call"}, "crm-a"
    )
    session.flush()

    assert row.changes == {"type": {"from": None, "to": "call"}}
    assert row.actor_type == "user"
    assert row.org_id == ORG_ID
    session.rollback()
