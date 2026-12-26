"""Tests unitaires Lot 4 (Étape 2) : recommandations locales et bandes-annonces TMDB."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from src.adapters.api.cache import APICache
from src.adapters.api.tmdb_client import TMDBClient
from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import MovieModel, SeriesModel
from src.services.recommendations import get_similar_movies, get_similar_series
from src.web.app import app


@pytest.fixture
def mem_session():
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def test_similar_movies_ranks_same_director_cast_and_genres_locally(
    mem_session: Session,
):
    target = MovieModel(
        title="Inception",
        year=2010,
        director="Christopher Nolan",
        cast_json=json.dumps(["Leonardo DiCaprio", "Joseph Gordon-Levitt"]),
        genres_json=json.dumps(["Science-Fiction", "Action", "Thriller"]),
        imdb_rating=8.8,
    )
    same_dir = MovieModel(
        title="Interstellar",
        year=2014,
        director="Christopher Nolan",
        cast_json=json.dumps(["Matthew McConaughey"]),
        genres_json=json.dumps(["Science-Fiction", "Drame"]),
        imdb_rating=8.7,
    )
    same_actor_genre = MovieModel(
        title="Shutter Island",
        year=2010,
        director="Martin Scorsese",
        cast_json=json.dumps(["Leonardo DiCaprio"]),
        genres_json=json.dumps(["Thriller"]),
        imdb_rating=8.2,
    )
    unrelated = MovieModel(
        title="Amélie Poulain",
        year=2001,
        director="Jean-Pierre Jeunet",
        cast_json=json.dumps(["Audrey Tautou"]),
        genres_json=json.dumps(["Comédie", "Romance"]),
        imdb_rating=8.3,
    )
    mem_session.add_all([target, same_dir, same_actor_genre, unrelated])
    mem_session.commit()
    for m in (target, same_dir, same_actor_genre, unrelated):
        mem_session.refresh(m)

    recs = get_similar_movies(mem_session, target, limit=6)
    titles = [r["title"] for r in recs]

    assert "Inception" not in titles
    assert "Amélie Poulain" not in titles
    assert titles == ["Interstellar", "Shutter Island"]
    assert "Christopher Nolan" in recs[0]["reason"]


def test_similar_series_finds_matching_creator_and_genres(mem_session: Session):
    target = SeriesModel(
        title="Breaking Bad",
        year=2008,
        director="Vince Gilligan",
        genres_json=json.dumps(["Drame", "Crime"]),
        imdb_rating=9.5,
    )
    spinoff = SeriesModel(
        title="Better Call Saul",
        year=2015,
        director="Vince Gilligan",
        genres_json=json.dumps(["Drame", "Crime"]),
        imdb_rating=9.0,
    )
    other = SeriesModel(
        title="Friends",
        year=1994,
        director="Marta Kauffman",
        genres_json=json.dumps(["Comédie"]),
        imdb_rating=8.9,
    )
    mem_session.add_all([target, spinoff, other])
    mem_session.commit()
    for s in (target, spinoff, other):
        mem_session.refresh(s)

    recs = get_similar_series(mem_session, target, limit=6)
    assert [r["title"] for r in recs] == ["Better Call Saul"]


@pytest.mark.asyncio
@respx.mock
async def test_tmdb_get_trailer_prefers_fr_then_falls_back_to_en_and_caches(
    tmp_path: Path,
):
    cache = APICache(cache_dir=str(tmp_path / "cache"))
    client = TMDBClient(api_key="test_key_32chars_123456789012345", cache=cache)

    route = respx.get("https://api.themoviedb.org/3/movie/27205/videos").mock(
        side_effect=[
            # 1) Appel FR vide -> fallback EN
            httpx.Response(200, json={"id": 27205, "results": []}),
            # 2) Appel EN retourne un teaser et un trailer officiel YouTube
            httpx.Response(
                200,
                json={
                    "id": 27205,
                    "results": [
                        {
                            "site": "YouTube",
                            "type": "Teaser",
                            "official": True,
                            "key": "teaser123",
                            "name": "Teaser",
                        },
                        {
                            "site": "YouTube",
                            "type": "Trailer",
                            "official": True,
                            "key": "YoHD9XEInc0",
                            "name": "Official Trailer",
                        },
                    ],
                },
            ),
        ]
    )

    try:
        trailer = await client.get_trailer("27205", media_type="movie")
        assert trailer == {
            "key": "YoHD9XEInc0",
            "name": "Official Trailer",
            "lang": "en-US",
        }
        assert len(route.calls) == 2

        # Deuxième appel : servi depuis le cache sans nouvelle requête HTTP
        trailer_cached = await client.get_trailer("27205", media_type="movie")
        assert trailer_cached == trailer
        assert len(route.calls) == 2
    finally:
        await client.close()
        cache.close()


def test_trailer_route_and_recommendations_rendered_on_detail_pages(
    tmp_path: Path, monkeypatch
):
    engine = create_engine(f"sqlite:///{tmp_path}/detail_lot4.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)

    with Session(engine) as s:
        m1 = MovieModel(
            title="Inception",
            year=2010,
            tmdb_id=27205,
            director="Christopher Nolan",
            genres_json=json.dumps(["Science-Fiction", "Thriller"]),
            imdb_rating=8.8,
        )
        m2 = MovieModel(
            title="Tenet",
            year=2020,
            tmdb_id=577922,
            director="Christopher Nolan",
            genres_json=json.dumps(["Science-Fiction", "Action"]),
            imdb_rating=7.3,
        )
        s.add_all([m1, m2])
        s.commit()
        s.refresh(m1)
        s.refresh(m2)
        m1_id = m1.id

    fake_tmdb = MagicMock()
    fake_tmdb.get_trailer = AsyncMock(
        return_value={"key": "YoHD9XEInc0", "name": "Bande-annonce VF", "lang": "fr-FR"}
    )
    fake_share = MagicMock()
    fake_share.get_active_share.return_value = None
    fake_container = MagicMock()
    fake_container.tmdb_client.return_value = fake_tmdb
    fake_container.share_service.return_value = fake_share
    app.state.container = fake_container

    client = TestClient(app)

    # Fiche film : bouton Bande-annonce + bloc Dans votre vidéothèque (Tenet)
    resp = client.get(f"/library/movies/{m1_id}")
    assert resp.status_code == 200
    assert f"/library/movies/{m1_id}/trailer" in resp.text
    assert "Dans votre vidéothèque" in resp.text
    assert "Tenet" in resp.text

    # Modale bande-annonce
    r_tr = client.get(f"/library/movies/{m1_id}/trailer")
    assert r_tr.status_code == 200
    assert "youtube-nocookie.com/embed/YoHD9XEInc0" in r_tr.text
    assert "Bande-annonce VF" in r_tr.text

    # Cas sans bande-annonce disponible
    fake_tmdb.get_trailer = AsyncMock(return_value=None)
    r_none = client.get(f"/library/movies/{m1_id}/trailer")
    assert r_none.status_code == 200
    assert "Aucune bande-annonce" in r_none.text
