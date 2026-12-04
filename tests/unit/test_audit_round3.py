"""Tests de non-régression pour les constats du round 3 (M5, m4, m5)."""

from pathlib import Path

import pytest
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence.models import MovieModel
from src.services.sandbox_audit import MISSING, REPLACED, SandboxAuditor


class TestM5SandboxNonCanonicalPart:
    """M5 : les noms non canoniques (sans `(Année)`) gardent la détection de partie."""

    @pytest.mark.parametrize(
        "sandboxed",
        [
            "Kill.Bill.2003.CD2.avi",
            "Kill.Bill.2003.Part.2.1080p.mkv",
            "Kill.Bill.2003.Disc.2.mkv",
        ],
    )
    def test_noncanonical_part2_stays_missing_when_only_part1_lives(
        self, tmp_path: Path, sandboxed: str
    ):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)
        storage, sandbox = tmp_path / "storage", tmp_path / ".sandbox"
        storage.mkdir()
        sandbox.mkdir()
        live = storage / "Kill Bill (2003) FR 1080p.mkv"
        live.write_bytes(b"live")

        with Session(engine) as session:
            session.add(MovieModel(title="Kill Bill", year=2003, file_path=str(live)))
            session.commit()
            auditor = SandboxAuditor(session, sandbox).prime()
            sb = sandbox / sandboxed
            sb.write_bytes(b"old")
            audit = auditor.audit(sb)
            assert audit.status == MISSING
            assert audit.replacement_path is None

    def test_canonical_title_with_part2_before_year_still_replaced(
        self, tmp_path: Path
    ):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)
        storage, sandbox = tmp_path / "storage", tmp_path / ".sandbox"
        storage.mkdir()
        sandbox.mkdir()
        live = storage / "Hunger Games - La Révolte, partie 2 (2015) MULTi 1080p.mkv"
        live.write_bytes(b"live")

        with Session(engine) as session:
            session.add(
                MovieModel(
                    title="Hunger Games - La Révolte, partie 2",
                    year=2015,
                    file_path=str(live),
                )
            )
            session.commit()
            auditor = SandboxAuditor(session, sandbox).prime()
            sb = sandbox / "Hunger Games - La Révolte, partie 2 (2015) FR 720p.mkv"
            sb.write_bytes(b"old")
            audit = auditor.audit(sb)
            assert audit.status == REPLACED
            assert audit.replacement_path == live


class TestM4MinorSandboxBlockedFeedback:
    """m4 : un garde-fou sandbox bloqué doit signaler l'échec et ne pas transférer en double."""

    def test_sandbox_existing_returns_bool(self, tmp_path: Path):
        from src.web.routes.transfer import _sandbox_existing

        storage, video, sandbox = (
            tmp_path / "storage",
            tmp_path / "video",
            tmp_path / "sandbox",
        )
        s_dir = storage / "Films" / "Drame" / "Film Multi (2020)"
        v_dir = video / "Films" / "Drame" / "Film Multi (2020)"
        s_dir.mkdir(parents=True)
        v_dir.mkdir(parents=True)
        for name in ("Film Multi (2020) Part 1.mkv", "Film Multi (2020) Part 2.mkv"):
            (s_dir / name).write_bytes(b"data")
            (v_dir / name).symlink_to(s_dir / name)

        # Dossier multi-vidéos sans episode_key → bloqué (False)
        assert (
            _sandbox_existing(v_dir, sandbox, storage, video, episode_key=None) is False
        )
        assert len(list(s_dir.glob("*.mkv"))) == 2

        # Fichier plat unique → sandboxé (True)
        single = v_dir / "Film Multi (2020) Part 1.mkv"
        assert (
            _sandbox_existing(single, sandbox, storage, video, episode_key=None) is True
        )
        assert not single.exists()

    def test_keep_new_aborts_transfer_when_sandbox_blocked(self, tmp_path: Path):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from src.web.routes.transfer import TransferProgress, _run_web_transfer

        storage, video = tmp_path / "storage", tmp_path / "video"
        s_dir = storage / "Films" / "Drame" / "Film Multi (2020)"
        v_dir = video / "Films" / "Drame" / "Film Multi (2020)"
        s_dir.mkdir(parents=True)
        v_dir.mkdir(parents=True)
        for name in ("Part 1.mkv", "Part 2.mkv"):
            (s_dir / name).write_bytes(b"old")
            (v_dir / name).symlink_to(s_dir / name)

        src = tmp_path / "incoming.mkv"
        src.write_bytes(b"new")

        settings = SimpleNamespace(storage_dir=storage, video_dir=video)
        transferer = MagicMock()
        container = MagicMock()
        container.config.return_value = settings
        container.transferer_service.return_value = transferer

        duplicate_match = SimpleNamespace(existing_dir=v_dir, quality=None)
        transfers = [
            {
                "source": src,
                "destination": s_dir / "Film Multi (2020) 1080p.mkv",
                "symlink_destination": v_dir / "Film Multi (2020) 1080p.mkv",
                "new_filename": "Film Multi (2020) 1080p.mkv",
                "is_series": False,
                "has_duplicate": True,
                "duplicate_match": duplicate_match,
                "duplicate_resolution": "keep_new",
            }
        ]
        progress = TransferProgress()

        asyncio.run(_run_web_transfer(container, transfers, progress, dry_run=False))

        transferer.transfer_file.assert_not_called()
        assert progress.transferred == 0
        assert progress.errors == 1
        assert any("remplacement non effectué" in msg for msg in progress.error_files)
        assert len(list(s_dir.glob("*.mkv"))) == 2


class TestM5MinorSeriesMergeMultipleBetterAbsorbed:
    """m5 : si plusieurs copies absorbées battent le récipiendaire, seule la meilleure est gardée."""

    def test_merge_keeps_only_single_best_copy_among_two_better_absorbed(
        self, tmp_path: Path
    ):
        from sqlalchemy import event
        from sqlmodel import select

        from src.adapters.file_system import FileSystemAdapter
        from src.infrastructure.persistence.models import EpisodeModel, SeriesModel
        from src.infrastructure.persistence.repositories.episode_repository import (
            SQLModelEpisodeRepository,
        )
        from src.infrastructure.persistence.repositories.series_repository import (
            SQLModelSeriesRepository,
        )
        from src.services.duplicate_detector import DuplicateDetector
        from src.services.organizer import OrganizerService
        from src.services.renamer import RenamerService
        from src.services.series_merge import SeriesMergeService

        engine = create_engine("sqlite:///:memory:")

        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        SQLModel.metadata.create_all(engine)

        storage, video = tmp_path / "storage", tmp_path / "video"
        storage.mkdir()
        video.mkdir()
        paths = {}
        for name in ("r.mkv", "a1.mkv", "a2.mkv"):
            p = storage / name
            p.write_bytes(b"data")
            paths[name] = str(p)

        with Session(engine) as session:
            rec = SeriesModel(title="Doctor Who", tmdb_id=57243)
            absb = SeriesModel(title="Doctor Who (2005)", tvdb_id=78804, tmdb_id=57243)
            session.add(rec)
            session.add(absb)
            session.flush()

            session.add(
                EpisodeModel(
                    series_id=rec.id,
                    season_number=1,
                    episode_number=1,
                    title="Rose",
                    file_path=paths["r.mkv"],
                    resolution="720x576",
                    codec_video="x264",
                    file_size_bytes=100,
                )
            )
            session.add(
                EpisodeModel(
                    series_id=absb.id,
                    season_number=1,
                    episode_number=1,
                    title="Rose",
                    file_path=paths["a1.mkv"],
                    resolution="1920x1080",
                    codec_video="x265",
                    file_size_bytes=2_000_000_000,
                )
            )
            session.add(
                EpisodeModel(
                    series_id=absb.id,
                    season_number=1,
                    episode_number=1,
                    title="Rose",
                    file_path=paths["a2.mkv"],
                    resolution="3840x2160",
                    codec_video="x265",
                    file_size_bytes=4_000_000_000,
                )
            )
            session.commit()

            svc = SeriesMergeService(
                session=session,
                file_system=FileSystemAdapter(),
                organizer=OrganizerService(),
                renamer=RenamerService(),
                duplicate_detector=DuplicateDetector(),
                series_repo=SQLModelSeriesRepository(session),
                episode_repo=SQLModelEpisodeRepository(session),
                video_dir=video,
            )
            svc.merge(rec.id, absb.id)

            eps = session.exec(
                select(EpisodeModel).where(EpisodeModel.series_id == rec.id)
            ).all()
            assert len(eps) == 1
            assert Path(eps[0].file_path).name == "a2.mkv"
