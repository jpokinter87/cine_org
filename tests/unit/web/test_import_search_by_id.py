"""Tests : recherche par identifiant externe dans l'écran Import.

Pour un épisode, un ID TMDB doit être cherché parmi les séries : TMDB numérote
films et séries séparément, et retenir un film rangerait l'épisode en film.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from src.core.ports.api_clients import MediaDetails
from src.services.validation import ValidationService
from src.web.routes import validation as mod

SERIE = MediaDetails(id="245078", title="Deep", year=2026, is_tv=True)
FILM = MediaDetails(id="245078", title="Potraga", year=2013)
SERIE_TVDB = MediaDetails(id="478436", title="Deep", year=2026)

EPISODE = "Deep.S01E02.1080p.mkv"


@pytest.fixture
def search():
    """Lance la recherche pour un fichier donné et retourne le HTML."""
    tmdb = MagicMock(_api_key="cle")
    tmdb.get_details = AsyncMock(return_value=FILM)
    tmdb.get_tv_details = AsyncMock(return_value=SERIE)
    tmdb.find_by_imdb_id = AsyncMock(return_value=FILM)
    tvdb = MagicMock(_api_key="cle")
    tvdb.get_details = AsyncMock(return_value=SERIE_TVDB)

    def _search(filename, id_type, value, candidates=()):
        repo = MagicMock()
        repo.get_by_id.return_value = SimpleNamespace(
            video_file=SimpleNamespace(filename=filename, media_info=None),
            candidates=list(candidates),
        )
        container = MagicMock()
        container.validation_service.return_value = ValidationService(
            pending_repo=repo, matcher=MagicMock(), tmdb_client=tmdb, tvdb_client=tvdb
        )
        app = FastAPI()
        app.include_router(mod.router)
        app.state.container = container
        resp = TestClient(app).get(
            "/validation/1/search-id", params={"id_type": id_type, "id_value": value}
        )
        assert resp.status_code == 200
        return resp.text

    return _search


def test_episode_id_tmdb_propose_la_serie(search):
    html = search(EPISODE, "tmdb", "245078")

    assert "Deep" in html
    assert "Potraga" not in html
    assert 'value="tmdb_tv"' in html


def test_episode_id_imdb_d_un_film_refuse(search):
    html = search(EPISODE, "imdb", "tt0499549")

    assert "Aucun résultat" in html
    assert "Potraga" not in html


def test_episode_id_tvdb_garde_le_candidat_tvdb(search):
    """Le reste de la chaîne travaille sur TVDB : pas de détour par TMDB."""
    html = search(EPISODE, "tvdb", "478436")

    assert 'value="tvdb"' in html
    assert 'value="478436"' in html


def test_film_id_tmdb_inchange(search):
    html = search("Potraga.2013.1080p.mkv", "tmdb", "245078")

    assert "Potraga" in html
    assert 'value="tmdb"' in html


def test_film_mal_reconnu_en_serie_reste_corrigeable(search):
    """Des candidats TVDB erronés ne doivent pas empêcher de viser un film."""
    faux = {"id": "9", "title": "X", "year": 2013, "score": 50.0, "source": "tvdb"}
    html = search("Potraga.2013.1080p.mkv", "tmdb", "245078", [faux])

    assert "Potraga" in html
