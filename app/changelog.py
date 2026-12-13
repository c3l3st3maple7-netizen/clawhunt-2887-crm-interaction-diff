"""The shared change history, as the enterprise ticket publishes it.

``record_change`` keeps the exact signature from the history work order:

    record_change(session, object_type, object_id, action, before, after, actor,
                  reason=None, operation_id=None)

Two additive, keyword-only arguments exist for this ticket's registration layer:
``changes`` (a prepared envelope, needed because a summary edit stores a patch
rather than two full texts) and ``actor_type`` (``service`` for batch imports).
Neither changes what an existing caller passes, and swapping this body for the
real writer keeps both.

The tenant of the log row comes from ``session.info["org_id"]``: the request
dependency binds it once, so a log row can never be written without its tenant.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.models import ChangeLog


def jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def diff_values(before: dict[str, Any], after: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Field-wise ``{"from", "to"}`` for every changed key, in the order given."""
    changes: dict[str, dict[str, Any]] = {}
    for field, new_value in after.items():
        old_value = before.get(field)
        if jsonable(old_value) == jsonable(new_value):
            continue
        changes[field] = {"from": jsonable(old_value), "to": jsonable(new_value)}
    return changes


def record_change(
    session: Session,
    object_type: str,
    object_id: uuid.UUID,
    action: str,
    before: dict[str, Any],
    after: dict[str, Any],
    actor: str,
    reason: str | None = None,
    operation_id: uuid.UUID | None = None,
    *,
    changes: dict[str, Any] | None = None,
    actor_type: str | None = None,
) -> ChangeLog:
    org_id = session.info.get("org_id")
    if org_id is None:
        raise RuntimeError("session.info['org_id'] must be bound before writing a change log row")
    row = ChangeLog(
        org_id=org_id,
        site_id=session.info.get("site_id"),
        object_type=object_type,
        object_id=object_id,
        action=action,
        changes=changes if changes is not None else diff_values(before, after),
        actor_type=actor_type or session.info.get("actor_type", "user"),
        actor_id=actor,
        reason=reason,
        operation_id=operation_id,
    )
    session.add(row)
    session.flush()
    return row
