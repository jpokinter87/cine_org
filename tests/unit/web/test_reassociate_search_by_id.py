"""Tests : recherche par identifiant externe pour ré-associer une série.

L'ID proposé à la confirmation est relu dans l'espace TMDB des séries : un ID
TVDB, ou l'ID TMDB d'un film, y désignerait une tout autre série.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine
from starlette.testclient import TestClient

from src.core.ports.api_clients import MediaDetails
from src.infrastructure.persistence.models import SeriesModel
from src.services.validation import ValidationService

DEEP = MediaDetails(id="245078", title="Deep", year=2026, is_tv=True)
FILM = MediaDetails(id="245078", title="Potraga", year=2013)
DEEP_TVDB = MediaDetails(id="478436", title="Deep", year=2026)


@pytest.fixture
def client(monkeypatch):
    from src.web.routes.library import reassociate as mod

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        s.add(SeriesModel(id=1, title="À corriger", year=2026, tmdb_id=111))
        s.commit()

    def _fake_get_session():
        with Session(engine) as s:
            yield s

    monkeypatch.setattr(mod, "get_session", _fake_get_session)
    monkeypatch.setattr(mod, "_get_local_series_counts", lambda *_: (1, 1))

    tmdb = MagicMock(_api_key="cle")
    tmdb.get_details = AsyncMock(return_value=FILM)
    tmdb.get_tv_details = AsyncMock(return_value=DEEP)
    tmdb.find_by_external_id = AsyncMock(return_value=DEEP)
    tvdb = MagicMock(_api_key="cle")
    tvdb.get_details = AsyncMock(return_value=DEEP_TVDB)

    app = FastAPI()
    app.include_router(mod.router, prefix="/library")
    container = MagicMock()
    container.tmdb_client.return_value = tmdb
    container.validation_service.return_value = ValidationService(
        pending_repo=MagicMock(),
        matcher=MagicMock(),
        tmdb_client=tmdb,
        tvdb_client=tvdb,
    )
    app.state.container = container
    return TestClient(app, client=("127.0.0.1", 50000))


@pytest.mark.parametrize(("id_type", "value"), [("tmdb", "245078"), ("tvdb", "478436")])
def test_recherche_propose_la_serie_avec_son_id_tmdb(client, id_type, value):
    resp = client.get(
        "/library/series/1/reassociate/search-id",
        params={"id_type": id_type, "id_value": value},
    )

    assert resp.status_code == 200
    assert 'data-title="Deep"' in resp.text
    assert 'data-tmdb-id="245078"' in resp.text


def test_fermeture_de_la_confirmation_definie(client):
    """Le clic hors du dialogue appelle une fonction qui doit exister."""
    resp = client.get(
        "/library/series/1/reassociate/search-id",
        params={"id_type": "tmdb", "id_value": "245078"},
    )

    assert "hideReassociateConfirm()" in resp.text
    assert "window.hideReassociateConfirm = function" in resp.text
