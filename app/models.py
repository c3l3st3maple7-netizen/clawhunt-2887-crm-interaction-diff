"""Tables for S2-CRM-044: interaction plus the shared change log.

``crm_change_log`` belongs to the enterprise change-history ticket. The ticket is
not merged yet, so this module declares the table with the columns that ticket
publishes and :func:`app.changelog.record_change` writes into it. The replacement
point is the function body, not the schema: the columns here are the ones the
history endpoint reads.

``seq`` is a monotonic sequence: two edits inside the same millisecond still have
one unambiguous order, which is what patch replay and cursor pagination need.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    Identity,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core import Base, TenantMixin

OBJECT_TYPE_INTERACTION = "crm_interaction"

# The fields registered for change tracking on this object. Anything not listed is
# not part of the history contract and the API refuses it instead of writing a
# row the history ticket would not understand.
TRACKED_FIELDS: dict[str, str] = {
    "type": "str",
    "occurred_at": "datetime",
    "contact_id": "uuid",
    "duration_minutes": "int",
    "summary": "text",
    "next_action": "str",
    "next_action_due": "datetime",
    "lead_id": "uuid",
    "opportunity_id": "uuid",
}


class Interaction(TenantMixin, Base):
    __tablename__ = "crm_interaction"

    type: Mapped[str] = mapped_column(String(32), nullable=False, default="meeting")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    contact_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    duration_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    next_action: Mapped[str | None] = mapped_column(String(500), nullable=True)
    next_action_due: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lead_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    opportunity_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    # 1 on creation; each summary edit (and only a summary edit) moves it forward.
    summary_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __table_args__ = (
        Index("ix_crm_interaction_org_lead", "org_id", "lead_id"),
        Index("ix_crm_interaction_org_opportunity", "org_id", "opportunity_id"),
    )


class ChangeLog(Base):
    """Append-only history row; never updated, never soft-deleted."""

    __tablename__ = "crm_change_log"

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=False), nullable=False, unique=True)
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    object_type: Mapped[str] = mapped_column(String(32), nullable=False)
    object_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    changes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    operation_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_crm_change_log_object", "org_id", "object_type", "object_id", "seq"),
        Index("ix_crm_change_log_operation", "operation_id"),
    )
