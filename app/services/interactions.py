"""Interaction field registration, summary patch storage and history queries (S2-CRM-044)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from diff_match_patch import diff_match_patch
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.changelog import jsonable, record_change
from app.core import DomainError, utcnow
from app.iam import Principal, require
from app.models import OBJECT_TYPE_INTERACTION, TRACKED_FIELDS, ChangeLog, Interaction
from app.privacy import redact
from app.schemas import (
    BatchCreate,
    HistoryItem,
    HistoryOut,
    InteractionCreate,
    InteractionPatch,
)

DMP = diff_match_patch()
READ_PERMISSION = "crm.interaction.read"
SUMMARY = "summary"
# Fields logged on creation. The summary is not one of them: version 1 is the row
# itself, and every later summary edit stores a patch back to the version before it.
CREATION_EXCLUDED = (SUMMARY,)


def bind(session: Session, principal: Principal) -> None:
    """Tenant for the change log rows written during this request."""
    session.info["org_id"] = principal.org_id
    session.info["actor_type"] = "user"


def summary_patch(old: str, new: str) -> dict[str, Any]:
    """Patch that turns *new* back into *old*; never two copies of the text."""
    patches = DMP.patch_make(new, old)
    return {"patch_to_old": DMP.patch_toText(patches), "old_len": len(old), "new_len": len(new)}


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _coerce(field: str, value: Any) -> Any:
    kind = TRACKED_FIELDS[field]
    if value is None:
        return None
    if kind == "datetime":
        return _as_utc(value if isinstance(value, datetime) else datetime.fromisoformat(str(value)))
    if kind == "int":
        return int(value)
    if kind == "uuid":
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    # Every free-text field is redacted before it is stored or diffed, so a phone
    # number typed into next_action cannot survive in the history either.
    return redact(str(value))


def _creation_fields(row: Interaction) -> dict[str, Any]:
    return {
        field: jsonable(getattr(row, field))
        for field in TRACKED_FIELDS
        if field not in CREATION_EXCLUDED
    }


def _build(principal: Principal, payload: InteractionCreate) -> Interaction:
    values: dict[str, Any] = {}
    for field in TRACKED_FIELDS:
        if not hasattr(payload, field):
            continue
        values[field] = _coerce(field, getattr(payload, field))
    return Interaction(org_id=principal.org_id, created_by=principal.user_id, **values)


def create_interaction(session: Session, principal: Principal, payload: InteractionCreate) -> Interaction:
    bind(session, principal)
    row = _build(principal, payload)
    session.add(row)
    session.flush()
    record_change(
        session,
        OBJECT_TYPE_INTERACTION,
        row.id,
        "create",
        {},
        _creation_fields(row),
        principal.user_id,
        changes={key: {"from": None, "to": value} for key, value in _creation_fields(row).items()},
    )
    session.commit()
    return row


def batch_create(session: Session, principal: Principal, payload: BatchCreate) -> tuple[list[Interaction], uuid.UUID]:
    """One transaction, one operation id, ``action=create`` and ``actor_type=service``."""
    bind(session, principal)
    session.info["actor_type"] = "service"
    operation_id = uuid.uuid4()
    rows = [_build(principal, item) for item in payload.items]
    session.add_all(rows)
    session.flush()
    for row in rows:
        fields = _creation_fields(row)
        record_change(
            session,
            OBJECT_TYPE_INTERACTION,
            row.id,
            "create",
            {},
            fields,
            principal.user_id,
            operation_id=operation_id,
            changes={key: {"from": None, "to": value} for key, value in fields.items()},
            actor_type="service",
        )
    session.commit()
    return rows, operation_id


def _load(session: Session, principal: Principal, interaction_id: uuid.UUID, *, lock: bool = False) -> Interaction:
    stmt = select(Interaction).where(
        Interaction.id == interaction_id, Interaction.org_id == principal.org_id
    )
    if lock:
        stmt = stmt.with_for_update()
    row = session.execute(stmt).scalar_one_or_none()
    if row is None:
        raise DomainError(
            404, "CRM_INTERACTION_NOT_FOUND", "interaction not found", {"id": str(interaction_id)}
        )
    return row


def update_interaction(
    session: Session, principal: Principal, interaction_id: uuid.UUID, payload: InteractionPatch
) -> tuple[Interaction, dict[str, Any]]:
    bind(session, principal)
    row = _load(session, principal, interaction_id, lock=True)
    provided = payload.model_dump(exclude_unset=True)
    changes: dict[str, Any] = {}
    for field, raw in provided.items():
        if field not in TRACKED_FIELDS:  # extra="forbid" already refuses these; belt and braces
            raise DomainError(422, "CRM_FIELD_NOT_TRACKED", f"{field} is not registered", {"field": field})
        old = getattr(row, field)
        new = _coerce(field, raw)
        if field == SUMMARY:
            # A missing note and an empty note are the same text version: "" is what
            # rebuild_summary returns for a null version, so writing null over "" must
            # not create a version whose text is identical to the one before it.
            if (old or "") == (new or ""):
                continue
            changes[SUMMARY] = summary_patch(old or "", new or "")
        else:
            if jsonable(old) == jsonable(new):
                continue
            changes[field] = {"from": jsonable(old), "to": jsonable(new)}
        setattr(row, field, new)
    if not changes:
        session.commit()
        return row, changes
    if SUMMARY in changes:
        row.summary_version += 1
    record_change(
        session,
        OBJECT_TYPE_INTERACTION,
        row.id,
        "update",
        {},
        {},
        principal.user_id,
        changes=changes,
    )
    session.commit()
    return row, changes


def _validate_limit(limit: int) -> int:
    if not 1 <= limit <= 100:
        raise DomainError(
            422,
            "CRM_HISTORY_LIMIT_OUT_OF_RANGE",
            "limit must be between 1 and 100",
            {"limit": limit, "default": 20, "max": 100},
        )
    return limit


def list_history(
    session: Session,
    principal: Principal,
    interaction_id: uuid.UUID,
    limit: int,
    cursor: str | None,
) -> HistoryOut:
    require(principal, READ_PERMISSION)
    bind(session, principal)
    _load(session, principal, interaction_id)
    limit = _validate_limit(limit)

    stmt = (
        select(ChangeLog)
        .where(
            ChangeLog.org_id == principal.org_id,
            ChangeLog.object_type == OBJECT_TYPE_INTERACTION,
            ChangeLog.object_id == interaction_id,
        )
        .order_by(ChangeLog.seq.desc())
        .limit(limit + 1)
    )
    if cursor:
        try:
            after_seq = int(cursor)
        except ValueError as exc:
            raise DomainError(
                422, "CRM_HISTORY_CURSOR_INVALID", "cursor is not a value returned by this endpoint", {"cursor": cursor}
            ) from exc
        if after_seq < 1:
            # seq starts at 1, so no request ever returns 0 or a negative cursor.
            raise DomainError(
                422, "CRM_HISTORY_CURSOR_INVALID", "cursor is not a value returned by this endpoint", {"cursor": cursor}
            )
        stmt = stmt.where(ChangeLog.seq < after_seq)

    rows = list(session.execute(stmt).scalars())
    has_more = len(rows) > limit
    rows = rows[:limit]

    items: list[HistoryItem] = []
    if rows:
        # Version of a row = 1 + the summary edits at or before it. Counted from the
        # table rather than by walking the page, because a later page starts below a
        # cursor and would otherwise re-count from the current version (the drift this
        # test reproduces). The newest row equals the interaction's summary_version.
        version = 1 + int(
            session.execute(
                select(func.count())
                .select_from(ChangeLog)
                .where(
                    ChangeLog.org_id == principal.org_id,
                    ChangeLog.object_type == OBJECT_TYPE_INTERACTION,
                    ChangeLog.object_id == interaction_id,
                    func.jsonb_exists(ChangeLog.changes, SUMMARY),
                    ChangeLog.seq <= rows[0].seq,
                )
            ).scalar_one()
        )
        for log in rows:
            items.append(
                HistoryItem(
                    seq=log.seq,
                    action=log.action,
                    actor_type=log.actor_type,
                    actor_id=log.actor_id,
                    reason=log.reason,
                    changes=log.changes,
                    summary_version=version,
                    created_at=log.created_at,
                )
            )
            if SUMMARY in log.changes:
                version -= 1
    return HistoryOut(
        interaction_id=interaction_id,
        limit=limit,
        items=items,
        next_cursor=str(rows[-1].seq) if has_more and rows else None,
    )


def replay_summary(session: Session, row: Interaction, version: int) -> str:
    """Replay patches from the row's current text back to *version*.

    Shared by the API endpoint and by :func:`app.rebuild.rebuild_summary`, the
    verification tool the work order asks for, so both answer from one algorithm.
    """
    if version < 1 or version > row.summary_version:
        raise DomainError(
            422,
            "CRM_SUMMARY_VERSION_OUT_OF_RANGE",
            "no such summary version",
            {"version": version, "available": row.summary_version},
        )
    needed = row.summary_version - version
    text = row.summary or ""
    if needed == 0:
        return text

    logs = list(
        session.execute(
            select(ChangeLog)
            .where(
                ChangeLog.org_id == row.org_id,
                ChangeLog.object_type == OBJECT_TYPE_INTERACTION,
                ChangeLog.object_id == row.id,
                func.jsonb_exists(ChangeLog.changes, SUMMARY),
            )
            .order_by(ChangeLog.seq.desc())
            .limit(needed)
        ).scalars()
    )
    if len(logs) < needed:
        raise DomainError(
            409,
            "CRM_SUMMARY_HISTORY_INCOMPLETE",
            "fewer summary patches than versions exist",
            {"needed": needed, "found": len(logs)},
        )
    for log in logs:
        entry = log.changes[SUMMARY]
        text, applied = DMP.patch_apply(DMP.patch_fromText(entry["patch_to_old"]), text)
        if not all(applied):
            raise DomainError(
                409,
                "CRM_SUMMARY_PATCH_CONFLICT",
                "a stored patch no longer applies to the text",
                {"seq": log.seq},
            )
        if len(text) != entry["old_len"]:
            raise DomainError(
                409,
                "CRM_SUMMARY_LENGTH_MISMATCH",
                "replayed text does not match the recorded length",
                {"seq": log.seq, "expected": entry["old_len"], "actual": len(text)},
            )
    return text


def rebuild_summary(
    session: Session, principal: Principal, interaction_id: uuid.UUID, version: int
) -> str:
    """Permission-checked entry point used by ``GET /summary``."""
    require(principal, READ_PERMISSION)
    bind(session, principal)
    row = _load(session, principal, interaction_id)
    return replay_summary(session, row, version)


def now() -> datetime:
    return utcnow()
