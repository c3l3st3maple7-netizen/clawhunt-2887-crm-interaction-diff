"""Fixtures: a real PostgreSQL 16 schema and helpers that go through the API."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

if not os.environ.get("DATABASE_URL"):
    raise RuntimeError(
        "DATABASE_URL must point at a PostgreSQL 16 database; run `sh scripts/test.sh` "
        "or export a DSN such as postgresql+psycopg://user:pass@127.0.0.1:5432/db"
    )

from app import core  # noqa: E402
from app.main import app  # noqa: E402
from app.models import ChangeLog, Interaction  # noqa: E402

ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
OTHER_ORG_ID = uuid.UUID("99999999-9999-4999-8999-999999999999")
SITE_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
OCCURRED = datetime(2026, 12, 10, 2, 0, tzinfo=UTC)

TABLES = ("crm_change_log", "crm_interaction")


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    engine = core.get_engine()
    core.Base.metadata.create_all(engine)
    yield engine


@pytest.fixture()
def truncate_all(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))


@pytest.fixture()
def session(engine: Engine, truncate_all: None) -> Iterator[Session]:
    session = core.get_session_factory()()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture()
def client() -> Iterator[TestClient]:
    with TestClient(app, headers={"X-User-Id": "crm-a", "X-Org-Id": str(ORG_ID)}) as test_client:
        yield test_client


def headers(
    *, user: str = "crm-a", permissions: tuple[str, ...] = (), org_id: uuid.UUID = ORG_ID
) -> dict[str, str]:
    return {"X-User-Id": user, "X-Org-Id": str(org_id), "X-Permissions": ",".join(permissions)}


READ = ("crm.interaction.read",)


def create_interaction(client: TestClient, **overrides):  # noqa: ANN201 - API helper
    body = {
        "type": "meeting",
        "occurred_at": OCCURRED.isoformat(),
        "summary": "初次拜访，了解场地需求",
        "next_action": "发送报价",
    }
    body.update(overrides)
    response = client.post("/api/crm/interactions", json=body, headers=headers())
    assert response.status_code == 201, response.text
    return response.json()


def patch_interaction(client: TestClient, interaction_id: str, **fields):  # noqa: ANN201
    return client.patch(
        f"/api/crm/interactions/{interaction_id}", json=fields, headers=headers()
    )


def history(client: TestClient, interaction_id: str, **params):  # noqa: ANN201
    return client.get(
        f"/api/crm/interactions/{interaction_id}/history", params=params, headers=headers(permissions=READ)
    )


def logs_of(session: Session, interaction_id: uuid.UUID) -> list[ChangeLog]:
    session.expire_all()
    return list(
        session.execute(
            select(ChangeLog)
            .where(ChangeLog.object_id == interaction_id)
            .order_by(ChangeLog.seq)
        ).scalars()
    )


def stored(session: Session, interaction_id: uuid.UUID) -> Interaction:
    session.expire_all()
    return session.execute(select(Interaction).where(Interaction.id == interaction_id)).scalar_one()
