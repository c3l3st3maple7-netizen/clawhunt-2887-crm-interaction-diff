"""The work order's verification tool: ``rebuild_summary(interaction_id, version)``.

The history API is the product surface; this function is the offline check an
operator (or a test) runs against the database to prove that the patches stored in
``crm_change_log.changes.summary`` really do reproduce every past body:

    from app.rebuild import rebuild_summary
    assert rebuild_summary(interaction_id, 3) == "第二稿：……"

It is deliberately callable with just the two arguments the work order names. A
session may be passed in, and an organisation may be pinned, but neither is
required; the API path keeps its own permission-checked and tenant-scoped entry
point (:func:`app.services.interactions.rebuild_summary`).
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import core
from app.core import DomainError
from app.models import Interaction
from app.services.interactions import replay_summary

__all__ = ["rebuild_summary"]


def rebuild_summary(
    interaction_id: uuid.UUID | str,
    version: int,
    *,
    session: Session | None = None,
    org_id: uuid.UUID | str | None = None,
) -> str:
    """Return the summary text as it stood at *version* (1 = the created body).

    Raises ``DomainError`` (404 when the interaction does not exist, 422 when the
    version is outside 1..summary_version, 409 when the stored patches cannot
    reproduce the body). ``version`` is an ``Any``-free int; a string is refused
    rather than silently coerced, so a caller cannot mistake a cursor for a version.
    """
    if not isinstance(version, int) or isinstance(version, bool):
        raise DomainError(
            422, "CRM_SUMMARY_VERSION_INVALID", "version must be an integer", {"version": str(version)}
        )
    target = _uuid(interaction_id)
    owns_session = session is None
    active: Session = session if session is not None else core.get_session_factory()()
    try:
        stmt = select(Interaction).where(Interaction.id == target)
        if org_id is not None:
            stmt = stmt.where(Interaction.org_id == _uuid(org_id))
        row = active.execute(stmt).scalar_one_or_none()
        if row is None:
            raise DomainError(
                404, "CRM_INTERACTION_NOT_FOUND", "interaction not found", {"id": str(target)}
            )
        return replay_summary(active, row, version)
    finally:
        if owns_session:
            active.close()


def _uuid(value: uuid.UUID | str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise DomainError(
            422, "CRM_INTERACTION_ID_INVALID", "interaction id is not a UUID", {"id": str(value)}
        ) from exc
