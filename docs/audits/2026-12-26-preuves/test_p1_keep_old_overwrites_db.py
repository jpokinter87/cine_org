"""P1 — C1 : _run_web_transfer persiste un doublon rejeté (keep_old) et écrase la fiche DB.

En fin de `_run_web_transfer` (`src/web/routes/transfer.py:1222-1226`), la liste
`done` passée à `persist_transfers()` sélectionne tout transfert dont le chemin
`destination` existe sur disque — même si le fichier n'a pas été transféré
(`keep_old`, `keep_old_trash`, `skip`, `DUPLICATE`, sandbox bloqué).
Un échec = la fiche d'un film 4K existant a été écrasée par les métadonnées d'un
fichier 720p rejeté via `keep_old`.
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from sqlmodel import Session, SQLModel, create_engine, select

from src.core.entities.media import Movie
from src.infrastructure.persistence.models import MovieModel
from src.web.routes.transfer import TransferProgress, _run_web_transfer


def test_keep_old_does_not_overwrite_existing_movie_in_db(tmp_path: Path):
    storage, video = tmp_path / "storage", tmp_path / "video"
    dest_dir = storage / "Films" / "Drame" / "D"
    dest_dir.mkdir(parents=True)
    video.mkdir()

    existing_file = dest_dir / "Dune (2021) FR x265 2160p.mkv"
    existing_file.write_bytes(b"existing-4k")
    incoming = tmp_path / "Dune.2021.720p.x264.mkv"
    incoming.write_bytes(b"rejected-720p")

    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(
            MovieModel(
                tmdb_id=438631,
                title="Dune",
                year=2021,
                file_path=str(existing_file),
                resolution="3840x2160",
                codec_video="x265",
                file_size_bytes=20_000_000_000,
            )
        )
        session.commit()

    settings = SimpleNamespace(storage_dir=storage, video_dir=video)
    transferer = MagicMock()
    container = MagicMock()
    container.config.return_value = settings
    container.transferer_service.return_value = transferer
    container.session.side_effect = lambda: Session(engine)

    rejected_movie = Movie(
        tmdb_id=438631,
        title="Dune",
        year=2021,
        resolution="1280x720",
        codec_video="x264",
        file_size_bytes=1_000_000,
    )
    transfers = [
        {
            "source": incoming,
            "destination": existing_file,
            "symlink_destination": video / existing_file.name,
            "new_filename": existing_file.name,
            "is_series": False,
            "has_duplicate": True,
            "duplicate_match": SimpleNamespace(
                existing_dir=video / existing_file.name, quality=None
            ),
            "duplicate_resolution": "keep_old",
            "movie": rejected_movie,
        }
    ]
    progress = TransferProgress()

    asyncio.run(_run_web_transfer(container, transfers, progress, dry_run=False))

    with Session(engine) as session:
        movie = session.exec(
            select(MovieModel).where(MovieModel.tmdb_id == 438631)
        ).first()
        print(
            f"transferred={progress.transferred} | DB resolution={movie.resolution!r}, "
            f"codec={movie.codec_video!r}, size={movie.file_size_bytes}"
        )
        assert progress.transferred == 0
        assert movie.resolution == "3840x2160", (
            "la fiche existante a été écrasée malgré keep_old"
        )
        assert movie.codec_video == "x265"
        assert movie.file_size_bytes == 20_000_000_000
