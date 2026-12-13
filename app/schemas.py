"""Request and response bodies for interaction history."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class InteractionCreate(BaseModel):
    type: str = Field(default="meeting", max_length=32)
    occurred_at: datetime
    contact_id: uuid.UUID | None = None
    duration_minutes: int | None = Field(default=None, ge=0)
    summary: str | None = None
    next_action: str | None = Field(default=None, max_length=500)
    next_action_due: datetime | None = None
    lead_id: uuid.UUID | None = None
    opportunity_id: uuid.UUID | None = None


class InteractionPatch(BaseModel):
    # An unregistered field is a mistake, not something to drop silently.
    model_config = ConfigDict(extra="forbid")

    type: str | None = Field(default=None, max_length=32)
    occurred_at: datetime | None = None
    contact_id: uuid.UUID | None = None
    duration_minutes: int | None = Field(default=None, ge=0)
    summary: str | None = None
    next_action: str | None = Field(default=None, max_length=500)
    next_action_due: datetime | None = None
    lead_id: uuid.UUID | None = None
    opportunity_id: uuid.UUID | None = None


class InteractionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    type: str
    occurred_at: datetime
    contact_id: uuid.UUID | None
    duration_minutes: int | None
    summary: str | None
    next_action: str | None
    next_action_due: datetime | None
    lead_id: uuid.UUID | None
    opportunity_id: uuid.UUID | None
    summary_version: int
    created_at: datetime
    updated_at: datetime


class BatchCreate(BaseModel):
    items: list[InteractionCreate] = Field(min_length=1, max_length=200)


class BatchOut(BaseModel):
    created: list[InteractionOut]
    operation_id: uuid.UUID


class HistoryItem(BaseModel):
    seq: int
    action: str
    actor_type: str
    actor_id: str | None
    reason: str | None
    changes: dict[str, Any]
    summary_version: int
    created_at: datetime


class HistoryOut(BaseModel):
    interaction_id: uuid.UUID
    limit: int
    items: list[HistoryItem]
    next_cursor: str | None


class RebuildOut(BaseModel):
    interaction_id: uuid.UUID
    version: int
    summary: str
