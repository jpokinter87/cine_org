"""Tests de non-régression pour le Lot 2 de l'audit croisé (SQLite, repos, workflow, multi-parties, hash, merge, trash)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy import text
from sqlmodel import Session, SQLModel, create_engine, select

from src.services.anomaly_detector import ExcessSeasons
from src.adapters.cli.auto_validator import auto_validate_files
from src.core.entities.media import Episode, Series
from src.core.entities.video import PendingValidation, VideoFile
from src.core.ports.api_clients import MediaDetails, SearchResult
from src.core.value_objects.media_info import MediaInfo
from src.infrastructure.persistence.hash_service import (
    compute_file_hash,
    compute_full_file_hash,
)
from src.infrastructure.persistence.models import (
    MovieModel,
    MoviePartModel,
    SeriesModel,
    TrashModel,
)
from src.infrastructure.persistence.repositories.episode_repository import (
    SQLModelEpisodeRepository,
)
from src.infrastructure.persistence.repositories.series_repository import (
    SQLModelSeriesRepository,
)
from src.infrastructure.persistence.repositories.video_file_repository import (
    SQLModelVideoFileRepository,
)
from src.services.jellyfin.jellyfin_sync_service import JellyfinSyncService
from src.services.share.builder import JellyfinShareBuilder
from src.services.validation import ValidationService
from src.web.routes.library.delete import _delete_movie_record


class TestSqlitePragmasAndRepositories:
    def test_sqlite_pragmas_enabled_on_file_db(self, tmp_path: Path):
        db_path = tmp_path / "pragmas.db"
        engine = create_engine(f"sqlite:///{db_path}")
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
            assert conn.execute(text("PRAGMA journal_mode")).scalar().lower() == "wal"
            assert conn.execute(text("PRAGMA busy_timeout")).scalar() == 30000

    def test_series_repository_save_preserves_enriched_metadata(self):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)

        with Session(engine) as session:
            repo = SQLModelSeriesRepository(session)
            initial = repo.save(
                Series(
                    tvdb_id=42,
                    tmdb_id=99,
                    title="Dark",
                    original_title="Dark (DE)",
                    year=2017,
                    genres=("Drame", "Science-Fiction"),
                    overview="Synopsis complet",
                    poster_path="/poster.jpg",
                    director="Baran bo Odar",
                    cast=("Louis Hofmann", "Lisa Vicari"),
                )
            )
            assert initial.id is not None

            # Upsert partiel (comme lors d'un transfert d'épisode dans batch_builder)
            updated = repo.save(
                Series(
                    tvdb_id=42,
                    title="Dark",
                    year=2017,
                )
            )
            assert updated.original_title == "Dark (DE)"
            assert updated.director == "Baran bo Odar"
            assert updated.cast == ("Louis Hofmann", "Lisa Vicari")
            assert updated.overview == "Synopsis complet"
            assert updated.poster_path == "/poster.jpg"
            assert updated.tmdb_id == 99

    def test_video_file_repository_save_updates_path(self, tmp_path: Path):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)

        with Session(engine) as session:
            repo = SQLModelVideoFileRepository(session)
            saved = repo.save(
                VideoFile(
                    path=tmp_path / "old" / "movie.mkv",
                    filename="movie.mkv",
                    size_bytes=1234,
                )
            )
            saved.path = tmp_path / "new" / "movie.mkv"
            updated = repo.save(saved)
            assert updated.path == tmp_path / "new" / "movie.mkv"

    def test_episode_repository_save_updates_is_extra(self):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)

        with Session(engine) as session:
            series = SeriesModel(title="Show", year=2020)
            session.add(series)
            session.commit()
            session.refresh(series)

            repo = SQLModelEpisodeRepository(session)
            saved = repo.save(
                Episode(
                    series_id=str(series.id),
                    season_number=1,
                    episode_number=14,
                    title="Bonus",
                    is_extra=False,
                )
            )
            saved.is_extra = True
            updated = repo.save(saved)
            assert updated.is_extra is True


class TestAutoValidationBugs:
    @pytest.mark.asyncio
    async def test_duration_validated_candidate_not_overwritten_by_candidates_0(self):
        c0 = SearchResult(id="100", title="Wrong", year=2020, score=80.0, source="tmdb")
        c1 = SearchResult(id="200", title="Right", year=2020, score=79.0, source="tmdb")
        vf = VideoFile(
            id="1",
            path=Path("/downloads/Films/Film.2020.mkv"),
            filename="Film.2020.mkv",
            media_info=MediaInfo(duration_seconds=6000),
        )
        pending = PendingValidation(id="1", video_file=vf, candidates=[c0, c1])

        tmdb_client = AsyncMock()
        tmdb_client.get_details.side_effect = [
            MediaDetails(id="100", title="Wrong", duration_seconds=3000),
            MediaDetails(id="200", title="Right", duration_seconds=6010),
        ]

        service = MagicMock()
        service.collect_excess_seasons = AsyncMock(return_value=ExcessSeasons())
        service.collect_season_remap_ids = AsyncMock(return_value={})
        validated_ids = []

        async def _fake_validate(p, sr):
            validated_ids.append(sr.id)
            return MediaDetails(id=sr.id, title=sr.title)

        service.validate_candidate = _fake_validate

        res = await auto_validate_files([pending], service, tmdb_client=tmdb_client)
        assert len(res.auto_validated) == 1
        # Seul le candidat #2 (id="200") doit avoir été validé — jamais écrasé par "100"
        assert validated_ids == ["200"]

    def test_should_auto_validate_handles_duration_sorted_candidates(self):
        svc = ValidationService(pending_repo=MagicMock(), matcher=MagicMock())
        # Trié par durée : c[0]=96%, c[1]=70%, c[2]=96% (homonyme ambigu !)
        ambiguous = [
            SearchResult(id="1", title="A", score=96.0, source="tmdb"),
            SearchResult(id="2", title="B", score=70.0, source="tmdb"),
            SearchResult(id="3", title="A", score=96.0, source="tmdb"),
        ]
        assert svc.should_auto_validate(ambiguous) is False

        # Trié par durée : c[0]=95%, c[1]=70%, c[2]=100% (le meilleur score est en [2])
        wrong_first = [
            SearchResult(id="1", title="A", score=95.0, source="tmdb"),
            SearchResult(id="2", title="B", score=70.0, source="tmdb"),
            SearchResult(id="3", title="C", score=100.0, source="tmdb"),
        ]
        assert svc.should_auto_validate(wrong_first) is False


class TestMultiPartMoviesAndHashAndTrash:
    def test_jellyfin_sync_and_share_builder_include_part1(self, tmp_path: Path):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)

        p1 = tmp_path / "storage" / "Film (2020) Partie 1.mkv"
        p2 = tmp_path / "storage" / "Film (2020) Partie 2.mkv"
        p1.parent.mkdir(parents=True)
        p1.write_bytes(b"part1")
        p2.write_bytes(b"part2")

        with Session(engine) as session:
            movie = MovieModel(title="Film", year=2020, file_path=str(p1))
            session.add(movie)
            session.commit()
            session.refresh(movie)
            part2 = MoviePartModel(movie_id=movie.id, part_number=2, file_path=str(p2))
            session.add(part2)
            session.commit()

            sync = JellyfinSyncService(session, tmp_path / "jf")
            assert sync._movie_sources(movie, [part2]) == [p1, p2]

            builder = JellyfinShareBuilder(session, tmp_path / "partage")
            assert builder._movie_sources(movie, [part2]) == [p1, p2]

    def test_compute_file_hash_detects_change_in_1_to_2_mb_tail(self, tmp_path: Path):
        # Fichier de 1,5 Mo : la modification à 1,2 Mo était auparavant ignorée
        f1 = tmp_path / "a.bin"
        f2 = tmp_path / "b.bin"
        base = bytearray(b"\x00" * (1500 * 1024))
        f1.write_bytes(base)
        base[1200 * 1024] = 0xFF
        f2.write_bytes(base)

        assert compute_file_hash(f1) != compute_file_hash(f2)
        assert compute_full_file_hash(f1) != compute_full_file_hash(f2)

    def test_delete_movie_archives_parts_in_trash(self, tmp_path: Path):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)

        with Session(engine) as session:
            movie = MovieModel(
                title="Kill Bill", year=2003, file_path=str(tmp_path / "p1.mkv")
            )
            session.add(movie)
            session.commit()
            session.refresh(movie)
            session.add(
                MoviePartModel(
                    movie_id=movie.id,
                    part_number=2,
                    file_path=str(tmp_path / "p2.mkv"),
                )
            )
            session.commit()

            fs = MagicMock()
            _delete_movie_record(session, movie, fs, "test")
            session.commit()

            trash = session.exec(select(TrashModel)).first()
            assert trash is not None
            parts_meta = trash.entity_metadata.get("_movie_parts")
            assert isinstance(parts_meta, list) and len(parts_meta) == 1
            assert parts_meta[0]["part_number"] == 2
