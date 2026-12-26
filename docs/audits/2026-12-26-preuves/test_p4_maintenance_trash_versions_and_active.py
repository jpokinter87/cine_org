"""P4 — C4 : corbeille /maintenance (perte des versions à la restauration et
suppression physique d'un fichier vivant encore référencé au vidage).

Contrairement à `src/web/routes/library/trash.py`, les routes dupliquées dans
`src/web/routes/maintenance.py:994-1100` :
1. ne restaurent ni `_movie_versions` ni `_movie_parts` ;
2. suppriment `Path(meta['file_path'])` sans vérifier `active_paths`.
Un échec = versions perdues à la restauration ou fichier actif supprimé sur disque.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from sqlmodel import Session, SQLModel, create_engine, select

from src.infrastructure.persistence.models import (
    MovieModel,
    MovieVersionModel,
    TrashModel,
)
from src.web.routes.maintenance import (
    maintenance_empty_trash,
    maintenance_restore_trash,
)


def _master_request(container=None):
    return SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        scope={"server": ("127.0.0.1", 8000)},
        app=SimpleNamespace(state=SimpleNamespace(container=container)),
    )


def test_maintenance_restore_preserves_movie_versions(tmp_path: Path):
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)

    meta = {
        "title": "Apocalypse Now",
        "year": 1979,
        "file_path": str(tmp_path / "primary.mkv"),
        "_movie_versions": [
            {
                "file_path": str(tmp_path / "secondary.mkv"),
                "symlink_path": str(tmp_path / "secondary_link.mkv"),
                "resolution": "1920x1080",
            }
        ],
    }
    with Session(engine) as session:
        trash = TrashModel(
            entity_type="movie",
            original_id=42,
            metadata_json=json.dumps(meta),
            deletion_reason="batch_delete",
        )
        session.add(trash)
        session.commit()
        trash_id = trash.id

    def _gen():
        yield Session(engine)

    with patch("src.infrastructure.persistence.database.get_session", side_effect=_gen):
        resp = asyncio.run(maintenance_restore_trash(_master_request(), trash_id))
    assert resp.status_code == 200

    with Session(engine) as session:
        versions = session.exec(select(MovieVersionModel)).all()
        print(f"versions restaurées via /maintenance : {len(versions)}")
        assert len(versions) == 1, (
            "les MovieVersionModel archivées ont été perdues à la restauration /maintenance"
        )


def test_maintenance_empty_trash_protects_active_file(tmp_path: Path):
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)

    live_file = tmp_path / "shared_movie.mkv"
    live_file.write_bytes(b"precious-active-movie")

    with Session(engine) as session:
        session.add(MovieModel(title="Film Actif", year=2020, file_path=str(live_file)))
        session.add(
            TrashModel(
                entity_type="movie",
                original_id=99,
                metadata_json=json.dumps(
                    {"title": "Doublon DB", "file_path": str(live_file)}
                ),
                deletion_reason="duplicate",
            )
        )
        session.commit()

    def _delete(path: Path) -> bool:
        path.unlink()
        return True

    fs = MagicMock()
    fs.delete.side_effect = _delete
    container = MagicMock()
    container.file_system.return_value = fs

    def _gen():
        yield Session(engine)

    with patch("src.infrastructure.persistence.database.get_session", side_effect=_gen):
        resp = asyncio.run(maintenance_empty_trash(_master_request(container)))
    assert resp.status_code == 200

    print(f"fichier actif encore sur disque : {live_file.exists()}")
    assert live_file.exists(), (
        "maintenance_empty_trash a supprimé physiquement un fichier encore référencé par un film actif"
    )
