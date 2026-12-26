"""Audit C5 et m3 : rien de ce qui vient de l'URL n'est repris tel quel en HTML."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine
from sqlmodel.pool import StaticPool

from src.infrastructure.persistence.repositories.pending_validation_repository import (
    SQLModelPendingValidationRepository,
)
from src.services.validation import ValidationService
from src.web.routes import validation, workflow

PAYLOAD = "%22%3E%3Cimg%20src=x%20onerror=alert(1)%3E"


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        repo = SQLModelPendingValidationRepository(session)
        container = MagicMock()
        container.validation_service.return_value = ValidationService(repo, MagicMock())
        app = FastAPI()
        app.include_router(validation.router)
        app.include_router(workflow.router)
        app.state.container = container
        yield TestClient(app, client=("127.0.0.1", 50000))


@pytest.mark.parametrize(
    ("method", "path"),
    [("post", f"/{PAYLOAD}/play"), ("get", f"/{PAYLOAD}/play-status/0")],
)
def test_identifiant_echappe(client, method, path):
    response = getattr(client, method)(f"/validation{path}")
    assert response.status_code == 200
    assert "<img" not in response.text


def test_type_d_id_inconnu_refuse(client):
    url = "/validation/1/search-id?id_type=%3Cb%3E&id_value=1"
    assert client.get(url).status_code == 422


def test_identifiant_non_numerique_introuvable(client):
    """m3 : une chaîne quelconque répond 404, pas 500."""
    url = "/validation/abc/search-id?id_type=tmdb&id_value=1"
    assert client.get(url).status_code == 404


@pytest.mark.parametrize("action", ["accept", "trash"])
def test_titre_de_serie_echappe(client, action):
    group = MagicMock(
        tvdb_id=1,
        season_number=1,
        series_title="<img src=x>",
        series_year=2020,
        pendings=[],
        season_pendings=[],
        max_episode_number=1,
        tvdb_count=1,
    )
    client.app.state.workflow_progress = SimpleNamespace(
        anomaly_groups=[group], complete=True, error=None, incomplete_files=[]
    )
    client.app.state.container.validation_service.return_value.validate_candidate = (
        AsyncMock()
    )
    session = client.app.state.container.pending_validation_repository.return_value
    session._session.exec.return_value.first.return_value = None
    response = client.post(
        f"/workflow/anomalies/{action}", data={"tvdb_id": 1, "season": 1}
    )
    assert response.status_code == 200
    assert "<img" not in response.text
