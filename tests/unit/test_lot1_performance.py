"""Tests de performance Lot 1 (point 2.4) : élimination des N+1 et cache facettes."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import (
    EpisodeModel,
    MovieModel,
    MoviePartModel,
    SeriesModel,
)
from src.services.jellyfin.jellyfin_sync_service import JellyfinSyncService
from src.web.app import app


def _count_queries(engine):
    """Contexte comptant les requêtes SQL SELECT exécutées sur un engine."""
    queries: list[str] = []

    def _listener(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            queries.append(statement)

    event.listen(engine, "before_cursor_execute", _listener)
    return queries, lambda: event.remove(engine, "before_cursor_execute", _listener)


def test_collections_sans_n_plus_1(tmp_path: Path, monkeypatch):
    """30 collections en DB → au plus 4 requêtes SELECT (et non 61)."""
    engine = create_engine(
        f"sqlite:///{tmp_path}/test.db", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)

    with Session(engine) as session:
        for i in range(1, 31):
            session.add(
                MovieModel(
                    title=f"Saga {i} Film 1",
                    year=2000 + (i % 10),
                    collection_id=i,
                    collection_name=f"Collection {i}",
                    poster_path=f"/p{i}_1.jpg",
                )
            )
            session.add(
                MovieModel(
                    title=f"Saga {i} Film 2",
                    year=2005 + (i % 10),
                    collection_id=i,
                    collection_name=f"Collection {i}",
                    poster_path=f"/p{i}_2.jpg",
                )
            )
        session.commit()

    queries, detach = _count_queries(engine)
    try:
        client = TestClient(app, client=("127.0.0.1", 50000))
        resp = client.get("/library/collections")
    finally:
        detach()

    assert resp.status_code == 200
    assert "Collection 1" in resp.text
    assert "2001–2006" in resp.text
    assert len(queries) <= 4, f"Trop de requêtes SQL ({len(queries)}) : N+1 suspecté"


def test_jellyfin_sync_sans_n_plus_1(tmp_path: Path):
    """20 films + 10 séries synchronisés en exactement 4 SELECT (movies, parts, series, episodes)."""
    engine = create_engine(
        f"sqlite:///{tmp_path}/test.db", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(engine)

    media_dir = tmp_path / "storage"
    media_dir.mkdir()
    jf_dir = tmp_path / "jellyfin"

    with Session(engine) as session:
        for i in range(1, 21):
            f = media_dir / f"film_{i}.mkv"
            f.write_bytes(b"x")
            m = MovieModel(
                title=f"Film {i}", year=2020, tmdb_id=100 + i, file_path=str(f)
            )
            session.add(m)
            session.flush()
            if i == 1:
                f2 = media_dir / "film_1_pt2.mkv"
                f2.write_bytes(b"y")
                session.add(
                    MoviePartModel(movie_id=m.id, part_number=2, file_path=str(f2))
                )
        for i in range(1, 11):
            s = SeriesModel(title=f"Série {i}", year=2020, tvdb_id=200 + i)
            session.add(s)
            session.flush()
            ep_file = media_dir / f"s{i}_e1.mkv"
            ep_file.write_bytes(b"z")
            session.add(
                EpisodeModel(
                    series_id=s.id,
                    season_number=1,
                    episode_number=1,
                    title="Pilote",
                    file_path=str(ep_file),
                )
            )
        session.commit()

    queries, detach = _count_queries(engine)
    try:
        with Session(engine) as session:
            report = JellyfinSyncService(session, jf_dir).sync()
    finally:
        detach()

    assert report.movies == 20
    assert report.series == 10
    assert report.episodes == 10
    assert len(queries) == 4, f"Attendu 4 requêtes SELECT, reçu {len(queries)}"


def test_library_facets_cache_reutilise_puis_invalide_sur_mutation(tmp_path: Path):
    """Le cache de facettes évite les full-scans au 2e appel et se rafraîchit sur ajout."""
    from src.web.routes.library.browse import _get_library_facets

    engine = create_engine(
        f"sqlite:///{tmp_path}/test.db", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(engine)

    with Session(engine) as session:
        session.add(
            MovieModel(
                title="Film A",
                year=2020,
                genres_json='["Action"]',
                resolution="1920x1080",
                codec_video="x265",
                codec_audio="AC3",
                languages_json='["fr"]',
                updated_at=datetime(2026, 1, 1, 12, 0, 0),
            )
        )
        session.commit()

    # 1er appel : remplit le cache
    with Session(engine) as session:
        f1 = _get_library_facets(session)
    assert f1["genres"] == ["Action"]
    assert f1["years"] == [2020]

    # 2e appel identique : ne doit pas re-scanner genres_json ni languages_json
    queries, detach = _count_queries(engine)
    try:
        with Session(engine) as session:
            f2 = _get_library_facets(session)
    finally:
        detach()

    assert f2 == f1
    assert not any("genres_json" in q or "languages_json" in q for q in queries)

    # Ajout d'un film avec nouveau genre : le cache se rafraîchit automatiquement
    with Session(engine) as session:
        session.add(
            MovieModel(
                title="Film B",
                year=2024,
                genres_json='["Drame"]',
                updated_at=datetime(2026, 1, 1, 12, 0, 0) + timedelta(seconds=5),
            )
        )
        session.commit()

    with Session(engine) as session:
        f3 = _get_library_facets(session)
    assert f3["genres"] == ["Action", "Drame"]
    assert f3["years"] == [2024, 2020]
