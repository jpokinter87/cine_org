"""Versions d'un film : suppression, corbeille (restauration, vidage) et audit sandbox."""

import json
from pathlib import Path

from sqlmodel import SQLModel, Session, create_engine, select

from src.infrastructure.persistence.models import (
    MovieModel,
    MovieVersionModel,
    TrashModel,
)
from src.web.routes.library.delete import _delete_movie_record


class _FakeFS:
    def __init__(self):
        self.removed = []

    def remove_symlink(self, path: Path):
        self.removed.append(str(path))


def _session_with_versioned_movie():
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    session = Session(engine)
    movie = MovieModel(
        title="Gladiator",
        year=2000,
        tmdb_id=98,
        file_path="/storage/Gladiator (2000) 2160p.mkv",
    )
    session.add(movie)
    session.commit()
    session.refresh(movie)
    session.add(
        MovieVersionModel(
            movie_id=movie.id,
            file_path="/storage/Gladiator (2000) 1080p.mkv",
            symlink_path="/video/Gladiator (2000) 1080p.mkv",
            resolution="1920x1080",
        )
    )
    session.commit()
    return session, movie


def test_suppression_film_retire_et_archive_ses_versions():
    session, movie = _session_with_versioned_movie()
    fs = _FakeFS()

    _delete_movie_record(session, movie, fs, "test")
    session.commit()

    assert session.exec(select(MovieVersionModel)).all() == []
    assert "/video/Gladiator (2000) 1080p.mkv" in fs.removed
    (trash,) = session.exec(select(TrashModel)).all()
    archived = json.loads(trash.metadata_json)["_movie_versions"]
    assert archived[0]["file_path"] == "/storage/Gladiator (2000) 1080p.mkv"
    assert archived[0]["resolution"] == "1920x1080"


def test_audit_sandbox_connait_les_fichiers_de_versions():
    from src.services.sandbox_audit import SandboxAuditor

    session, _ = _session_with_versioned_movie()
    auditor = SandboxAuditor(session, Path("/sandbox"))
    auditor._build_index()
    paths = [entry[-1] for entries in auditor._movies.values() for entry in entries]
    assert "/storage/Gladiator (2000) 1080p.mkv" in paths


def _client_with_db(tmp_path):
    from fastapi.testclient import TestClient

    from src.infrastructure.persistence import database
    from src.web.app import app

    engine = create_engine(f"sqlite:///{tmp_path}/test.db")
    SQLModel.metadata.create_all(engine)
    database._engine = engine
    return TestClient(app, client=("127.0.0.1", 50000)), engine


def test_restauration_corbeille_recree_les_versions(tmp_path):
    client, engine = _client_with_db(tmp_path)
    meta = {
        "title": "Gladiator",
        "year": 2000,
        "file_path": "/storage/Gladiator (2000) 2160p.mkv",
        "_movie_versions": [
            {
                "id": 7,
                "movie_id": 1,
                "file_path": "/storage/Gladiator (2000) 1080p.mkv",
                "resolution": "1920x1080",
            }
        ],
    }
    with Session(engine) as s:
        trash = TrashModel(
            entity_type="movie", original_id=1, metadata_json=json.dumps(meta)
        )
        s.add(trash)
        s.commit()
        trash_id = trash.id

    assert client.post(f"/library/trash/{trash_id}/restore").status_code == 200

    with Session(engine) as s:
        (movie,) = s.exec(select(MovieModel)).all()
        (version,) = s.exec(select(MovieVersionModel)).all()
        assert version.movie_id == movie.id
        assert version.file_path == "/storage/Gladiator (2000) 1080p.mkv"


def test_vider_corbeille_epargne_les_fichiers_de_versions_actives(tmp_path):
    client, engine = _client_with_db(tmp_path)
    kept = tmp_path / "Gladiator (2000) 1080p.mkv"
    kept.write_bytes(b"x")
    with Session(engine) as s:
        movie = MovieModel(title="Gladiator", year=2000, file_path="/autre.mkv")
        s.add(movie)
        s.commit()
        s.refresh(movie)
        s.add(MovieVersionModel(movie_id=movie.id, file_path=str(kept)))
        s.add(
            TrashModel(
                entity_type="movie",
                original_id=99,
                metadata_json=json.dumps({"title": "x", "file_path": str(kept)}),
            )
        )
        s.commit()

    from unittest.mock import MagicMock

    from src.web.app import app

    fs = MagicMock()
    fs.delete.side_effect = lambda path: Path(path).unlink() or True
    container = MagicMock()
    container.file_system.return_value = fs
    previous = getattr(app.state, "container", None)
    app.state.container = container
    try:
        assert client.post("/library/trash/empty").status_code == 200
    finally:
        app.state.container = previous
    assert kept.exists()
    fs.delete.assert_not_called()
