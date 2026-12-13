"""FastAPI surface for S2-CRM-044 (interaction change history and summary rebuild)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import core
from app.core import DomainError
from app.iam import Principal, principal_from_headers
from app.schemas import (
    BatchCreate,
    BatchOut,
    HistoryOut,
    InteractionCreate,
    InteractionOut,
    InteractionPatch,
    RebuildOut,
)
from app.services import interactions as service

app = FastAPI(title="member space · crm interaction history", version="1.0.0")


def get_session() -> Iterator[Session]:
    session = core.get_session_factory()()
    try:
        yield session
    finally:
        session.close()


SessionDep = Annotated[Session, Depends(get_session)]
PrincipalDep = Annotated[Principal, Depends(principal_from_headers)]


@app.exception_handler(DomainError)
def _domain_error(_request: Request, exc: DomainError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
    )


class PatchOut(BaseModel):
    interaction: InteractionOut
    changes: dict[str, object]


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/crm/interactions", response_model=InteractionOut, status_code=201)
def create_interaction(
    payload: InteractionCreate, session: SessionDep, principal: PrincipalDep
) -> InteractionOut:
    return InteractionOut.model_validate(service.create_interaction(session, principal, payload))


@app.post("/api/crm/interactions/batch", response_model=BatchOut, status_code=201)
def batch_create(payload: BatchCreate, session: SessionDep, principal: PrincipalDep) -> BatchOut:
    rows, operation_id = service.batch_create(session, principal, payload)
    return BatchOut(created=[InteractionOut.model_validate(row) for row in rows], operation_id=operation_id)


@app.patch("/api/crm/interactions/{interaction_id}", response_model=PatchOut)
def patch_interaction(
    interaction_id: uuid.UUID, payload: InteractionPatch, session: SessionDep, principal: PrincipalDep
) -> PatchOut:
    row, changes = service.update_interaction(session, principal, interaction_id, payload)
    return PatchOut(interaction=InteractionOut.model_validate(row), changes=changes)


@app.get("/api/crm/interactions/{interaction_id}/history", response_model=HistoryOut)
def history(
    interaction_id: uuid.UUID,
    session: SessionDep,
    principal: PrincipalDep,
    limit: Annotated[int, Query()] = 20,
    cursor: Annotated[str | None, Query()] = None,
) -> HistoryOut:
    return service.list_history(session, principal, interaction_id, limit, cursor)


@app.get("/api/crm/interactions/{interaction_id}/summary", response_model=RebuildOut)
def rebuild(
    interaction_id: uuid.UUID,
    session: SessionDep,
    principal: PrincipalDep,
    version: Annotated[int, Query(ge=1)],
) -> RebuildOut:
    text = service.rebuild_summary(session, principal, interaction_id, version)
    return RebuildOut(interaction_id=interaction_id, version=version, summary=text)
