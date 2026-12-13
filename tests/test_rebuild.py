"""AC1/AC3 surface: patch replay, the rebuild tool, and the size of a one-character change."""

from __future__ import annotations

import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core import DomainError
from app.models import ChangeLog, Interaction
from app.rebuild import rebuild_summary as rebuild_tool
from tests.conftest import READ, create_interaction, headers, logs_of, patch_interaction

# Creation body plus five consecutive edits: six versions in total, which is what
# "modified five times" means once version 1 (the created body) is counted.
VERSIONS = [
    "初稿：客户计划明年三月扩租，预算待定。",
    "初稿：客户计划明年三月扩租，预算 120 万元。",
    "第二稿：客户计划明年三月扩租，预算 120 万元，需 20 个工位。",
    "第二稿：客户计划明年三月扩租，预算 120 万元，需 20 个工位，要求朝南。",
    "终稿：客户计划明年三月扩租，预算 120 万元，需 20 个工位，要求朝南；下周三现场看场地。",
    "终稿：客户计划明年三月扩租，预算 120 万元，需 20 个工位，要求朝南；"
    "下周三现场看场地，法务与财务同行。",
]


def rebuild(client: TestClient, interaction_id: str, version: int):  # noqa: ANN201
    return client.get(
        f"/api/crm/interactions/{interaction_id}/summary",
        params={"version": version},
        headers=headers(permissions=READ),
    )


def test_five_edits_rebuild_every_historical_version(client: TestClient, session: Session) -> None:
    """AC1: 对同一纪要连续修改 5 次后，rebuild_summary 还原出的每个历史版本与当时正文完全一致（测试断言）."""
    created = create_interaction(client, summary=VERSIONS[0])
    for text in VERSIONS[1:]:  # exactly five consecutive edits
        response = patch_interaction(client, created["id"], summary=text)
        assert response.status_code == 200, response.text

    assert len(VERSIONS) == 6
    stored = session.execute(
        select(Interaction).where(Interaction.id == uuid.UUID(created["id"]))
    ).scalar_one()
    assert stored.summary_version == 6

    for index, expected in enumerate(VERSIONS, start=1):
        response = rebuild(client, created["id"], index)
        assert response.status_code == 200, response.text
        assert response.json()["summary"] == expected


def test_the_rebuild_tool_reproduces_every_version_without_the_api(
    client: TestClient, session: Session
) -> None:
    """The work order names rebuild_summary(interaction_id, version) as a tool function."""
    created = create_interaction(client, summary=VERSIONS[0])
    for text in VERSIONS[1:]:
        assert patch_interaction(client, created["id"], summary=text).status_code == 200

    interaction_id = uuid.UUID(created["id"])
    for index, expected in enumerate(VERSIONS, start=1):
        assert rebuild_tool(interaction_id, index, session=session) == expected
        # Called the way the work order writes it: id and version only.
        assert rebuild_tool(str(interaction_id), index) == expected


def test_the_rebuild_tool_can_be_pinned_to_one_tenant(
    client: TestClient, session: Session
) -> None:
    from tests.conftest import ORG_ID, OTHER_ORG_ID

    created = create_interaction(client, summary="单一租户")
    patch_interaction(client, created["id"], summary="单一租户，改一次")

    assert rebuild_tool(created["id"], 1, session=session, org_id=ORG_ID) == "单一租户"
    with pytest.raises(DomainError) as refused:
        rebuild_tool(created["id"], 1, session=session, org_id=OTHER_ORG_ID)
    assert refused.value.status_code == 404


def test_current_version_is_the_stored_text(client: TestClient) -> None:
    created = create_interaction(client, summary=VERSIONS[0])
    patch_interaction(client, created["id"], summary=VERSIONS[1])

    response = rebuild(client, created["id"], 2)

    assert response.status_code == 200
    assert response.json()["summary"] == VERSIONS[1]


def test_a_version_outside_the_range_is_refused(client: TestClient) -> None:
    created = create_interaction(client)

    too_high = rebuild(client, created["id"], 2)
    assert too_high.status_code == 422
    assert too_high.json()["error"]["code"] == "CRM_SUMMARY_VERSION_OUT_OF_RANGE"


def test_a_missing_patch_is_reported_not_guessed(client: TestClient, session: Session) -> None:
    created = create_interaction(client, summary=VERSIONS[0])
    patch_interaction(client, created["id"], summary=VERSIONS[1])
    # Simulate history that lost its oldest summary row.
    session.execute(
        delete(ChangeLog).where(
            ChangeLog.object_id == uuid.UUID(created["id"]), ChangeLog.seq == logs_of(session, uuid.UUID(created["id"]))[-1].seq
        )
    )
    session.commit()

    response = rebuild(client, created["id"], 1)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "CRM_SUMMARY_HISTORY_INCOMPLETE"


def test_a_tampered_patch_is_reported_not_returned_as_text(
    client: TestClient, session: Session
) -> None:
    created = create_interaction(client, summary="原正文")
    patch_interaction(client, created["id"], summary="新正文")
    log = logs_of(session, uuid.UUID(created["id"]))[-1]
    log.changes = {"summary": {**log.changes["summary"], "patch_to_old": "@@ -0,0 +1,1 @@\n+x\n"}}
    session.commit()

    response = rebuild(client, created["id"], 1)

    assert response.status_code in (409,)
    assert response.json()["error"]["code"] in {
        "CRM_SUMMARY_LENGTH_MISMATCH",
        "CRM_SUMMARY_PATCH_CONFLICT",
    }


def test_a_null_summary_versions_as_empty_text(client: TestClient) -> None:
    created = create_interaction(client, summary="有正文")

    response = patch_interaction(client, created["id"], summary=None)

    assert response.status_code == 200
    assert response.json()["interaction"]["summary"] is None
    assert response.json()["interaction"]["summary_version"] == 2
    assert rebuild(client, created["id"], 1).json()["summary"] == "有正文"
    # A null body and an empty body are one text version; the tool returns "" so that
    # "every historical version" is well defined instead of nullable.
    assert rebuild(client, created["id"], 2).json()["summary"] == ""


def test_writing_null_over_an_empty_summary_is_not_a_new_version(client: TestClient) -> None:
    created = create_interaction(client, summary="")

    response = patch_interaction(client, created["id"], summary=None)

    assert response.status_code == 200
    assert response.json()["changes"] == {}
    assert response.json()["interaction"]["summary_version"] == 1


def test_a_one_character_change_in_a_5000_character_note_stays_small(
    client: TestClient, session: Session
) -> None:
    """AC3: 5000 字纪要只改 1 个字时，该条历史 changes 的 JSON 长度小于 1000 字符（测试断言）."""
    long_text = "가" * 5000
    created = create_interaction(client, summary=long_text)
    # Exactly one character in the middle changes; the other 4,999 stay put.
    updated = "가" * 2500 + "나" + "가" * 2499

    response = patch_interaction(client, created["id"], summary=updated)

    assert response.status_code == 200
    log = logs_of(session, uuid.UUID(created["id"]))[-1]
    # Measured both ways: a checker that serialises with \uXXXX escapes must still be
    # under the limit, so the margin cannot depend on how the JSON is printed.
    assert len(json.dumps(log.changes, ensure_ascii=False)) < 1000
    assert len(json.dumps(log.changes)) < 1000
    assert set(log.changes["summary"]) == {"patch_to_old", "old_len", "new_len"}
    assert log.changes["summary"]["old_len"] == 5000
    assert log.changes["summary"]["new_len"] == 5000
    assert rebuild(client, created["id"], 1).json()["summary"] == long_text


def test_two_concurrent_summary_edits_keep_one_chain(client: TestClient, session: Session) -> None:
    """Two writers must serialise on the row lock, not fork the patch chain."""
    import threading

    from app import core
    from app.iam import Principal
    from app.schemas import InteractionPatch
    from app.services import interactions as service
    from tests.conftest import ORG_ID

    created = create_interaction(client, summary="base")
    interaction_id = uuid.UUID(created["id"])
    principal = Principal(user_id="crm-a", org_id=ORG_ID, permissions=frozenset())
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def worker(text: str) -> None:
        worker_session = core.get_session_factory()()
        try:
            barrier.wait(timeout=30)
            service.update_interaction(
                worker_session, principal, interaction_id, InteractionPatch(summary=text)
            )
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(exc)
        finally:
            worker_session.close()

    threads = [
        threading.Thread(target=worker, args=("concurrent-A",)),
        threading.Thread(target=worker, args=("concurrent-B",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not errors
    row = session.execute(
        select(Interaction).where(Interaction.id == interaction_id)
    ).scalar_one()
    session.refresh(row)
    assert row.summary_version == 3
    rebuilt = [rebuild_tool(interaction_id, version, session=session) for version in (1, 2, 3)]
    assert rebuilt[0] == "base"
    assert sorted(rebuilt[1:]) == ["concurrent-A", "concurrent-B"]
    assert rebuilt[2] == row.summary


def test_a_single_character_edit_at_either_end_stays_small(
    client: TestClient, session: Session
) -> None:
    """The patch must stay small wherever the one changed character sits."""
    long_text = "字" * 5000
    created = create_interaction(client, summary=long_text)

    for position in (0, 4999):
        edited = long_text[:position] + "改" + long_text[position + 1 :]
        interaction_id = created["id"] if position == 0 else create_interaction(
            client, summary=long_text
        )["id"]
        assert patch_interaction(client, interaction_id, summary=edited).status_code == 200
        log = logs_of(session, uuid.UUID(interaction_id))[-1]
        assert len(json.dumps(log.changes, ensure_ascii=False)) < 1000
        assert rebuild(client, interaction_id, 1).json()["summary"] == long_text
