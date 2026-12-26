"""Tests de non-régression pour le Round 2 de l'audit croisé (constats C1, M1-M4, m1-m2)."""

from __future__ import annotations

from pathlib import Path

from src.services.duplicate_detector import DuplicateDetector
from src.web.routes.transfer import _sandbox_existing


class TestC1FlatMovieSandbox:
    def test_keep_new_only_sandboxes_matching_flat_movie(self, tmp_path: Path):
        storage = tmp_path / "storage"
        video = tmp_path / "video"
        sandbox = tmp_path / "sandbox"
        s_dir = storage / "Films" / "Comédie" / "D"
        v_dir = video / "Films" / "Comédie" / "D"
        s_dir.mkdir(parents=True)
        v_dir.mkdir(parents=True)

        names = [
            "Dikkenek (2006) FR AC3 x264 1080p.mkv",
            "Le Dîner de cons (1998) FR AC3 x264 1080p.mkv",
            "Le Dernier Métro (1980) FR AC3 x264 720p.mkv",
        ]
        for n in names:
            (s_dir / n).write_bytes(b"x")
            (v_dir / n).symlink_to(s_dir / n)

        match = DuplicateDetector().detect_duplicate(
            title="Dikkenek", year=2006, video_dir=video, is_series=False
        )
        assert match is not None
        assert match.existing_dir == v_dir / names[0]

        _sandbox_existing(match.existing_dir, sandbox, storage, video, episode_key=None)

        moved = sorted(p.name for p in sandbox.rglob("*.mkv"))
        survivors = sorted(p.name for p in s_dir.glob("*.mkv"))
        symlinks = sorted(p.name for p in v_dir.glob("*.mkv"))

        assert moved == [names[0]]
        assert survivors == [names[2], names[1]]
        assert symlinks == [names[2], names[1]]

    def test_sandbox_existing_blocks_multi_video_directory_without_episode_key(
        self, tmp_path: Path
    ):
        storage = tmp_path / "storage"
        video = tmp_path / "video"
        sandbox = tmp_path / "sandbox"
        s_dir = storage / "Films" / "Comédie" / "D"
        v_dir = video / "Films" / "Comédie" / "D"
        s_dir.mkdir(parents=True)
        v_dir.mkdir(parents=True)

        for n in ("Film A (2000).mkv", "Film B (2001).mkv"):
            (s_dir / n).write_bytes(b"x")
            (v_dir / n).symlink_to(s_dir / n)

        # Même si on passe un dossier de subdivision à _sandbox_existing, il doit refuser
        _sandbox_existing(v_dir, sandbox, storage, video, episode_key=None)

        assert sorted(p.name for p in s_dir.glob("*.mkv")) == [
            "Film A (2000).mkv",
            "Film B (2001).mkv",
        ]
        assert list(sandbox.rglob("*.mkv")) == []


class TestM2ForeignKeysOnDeletes:
    def test_merge_with_duplicate_absorbed_episode_succeeds_under_fk(
        self, tmp_path: Path
    ):
        from sqlmodel import Session, SQLModel, create_engine, select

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
        SQLModel.metadata.create_all(engine)
        storage = tmp_path / "storage"
        video = tmp_path / "video"
        storage.mkdir()
        video.mkdir()

        with Session(engine) as session:
            rec = SeriesModel(title="Doctor Who", year=2005, tmdb_id=57243)
            absb = SeriesModel(title="Doctor Who (2005)", tvdb_id=78804, tmdb_id=57243)
            session.add(rec)
            session.add(absb)
            session.commit()
            session.refresh(rec)
            session.refresh(absb)

            for idx, (sid, name) in enumerate(
                [(rec.id, "r.mkv"), (absb.id, "a1.mkv"), (absb.id, "a2.mkv")]
            ):
                f = storage / name
                f.write_bytes(b"x")
                session.add(
                    EpisodeModel(
                        series_id=sid,
                        season_number=1,
                        episode_number=1,
                        title=f"Ep {idx}",
                        file_path=str(f),
                    )
                )
            session.commit()

            svc = SeriesMergeService(
                session=session,
                series_repo=SQLModelSeriesRepository(session),
                episode_repo=SQLModelEpisodeRepository(session),
                file_system=FileSystemAdapter(),
                organizer=OrganizerService(),
                renamer=RenamerService(),
                duplicate_detector=DuplicateDetector(),
                video_dir=video,
            )
            svc.merge(rec.id, absb.id)

            assert session.get(SeriesModel, absb.id) is None
            orphans = session.exec(
                select(EpisodeModel).where(EpisodeModel.series_id == absb.id)
            ).all()
            assert orphans == []


class TestM3DryRunProtectsWebQueue:
    def test_cleanup_dry_run_preserves_web_pending_and_avoids_fk_error(
        self, tmp_path: Path
    ):
        import asyncio
        from unittest.mock import MagicMock

        from sqlmodel import Session, SQLModel, create_engine, select

        from src.core.entities.video import PendingValidation, VideoFile
        from src.infrastructure.persistence.models import PendingValidationModel
        from src.infrastructure.persistence.repositories.pending_validation_repository import (
            SQLModelPendingValidationRepository,
        )
        from src.infrastructure.persistence.repositories.video_file_repository import (
            SQLModelVideoFileRepository,
        )
        from src.services.workflow.dataclasses import WorkflowState
        from src.services.workflow.transfer_step import TransferStepMixin

        engine = create_engine(f"sqlite:///{tmp_path}/dryrun.db")
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            vrepo = SQLModelVideoFileRepository(session)
            prepo = SQLModelPendingValidationRepository(session)
            path = Path("/downloads/Film.2020.mkv")

            vf = vrepo.save(VideoFile(path=path, filename=path.name))
            web = prepo.save(PendingValidation(video_file=vf, candidates=[{"id": "1"}]))

            # Dry-run crée une 2e PendingValidation sur le même VideoFile
            dry_pv = prepo.save(PendingValidation(video_file=vf, candidates=[]))
            state = WorkflowState(
                created_video_file_ids=[],
                created_pending_ids=[dry_pv.id],
            )
            helper = TransferStepMixin()
            container = MagicMock()
            container.pending_validation_repository.return_value = prepo
            container.video_file_repository.return_value = vrepo
            helper._container = container
            helper._console = MagicMock()

            asyncio.run(helper._cleanup_dry_run(state))

            remaining_ids = [
                p.id for p in session.exec(select(PendingValidationModel)).all()
            ]
            assert remaining_ids == [int(web.id)]


class TestM4SshCommandQuoting:
    def test_ssh_command_with_env_args_and_shell_metachars_in_filename(self):
        import subprocess
        from unittest.mock import patch

        from src.web.routes.library import player

        captured: dict[str, list[str]] = {}

        def fake_popen(args, **kw):
            captured["args"] = args

            class _P:
                pid = 1

            return _P()

        profile = {
            "ssh_user": "jp",
            "ssh_host": "salon",
            "command": "env DISPLAY=:0 printf %s",
            "remote_path_prefix": None,
            "local_path_prefix": None,
        }
        evil_path = Path("/media/Films/L'Été $(id) (2020).mkv")
        with patch.object(player.subprocess, "Popen", fake_popen):
            player._launch_ssh(profile, evil_path)

        remote_cmd = captured["args"][-1]
        proc = subprocess.run(["sh", "-c", remote_cmd], capture_output=True, text=True)
        assert proc.returncode == 0
        # Le nom du fichier est transmis littéralement sans exécution de $(id)
        assert proc.stdout == str(evil_path)


class TestM1GenreHierarchyStability:
    def test_observed_library_genre_combinations_stay_stable(self):
        from src.services.organizer import _map_genre_to_folder, get_priority_genre

        cases = [
            (("Documentaire", "Comédie"), "Documentaire"),
            (("Comédie", "Crime"), "Policier"),
            (("Drame", "Mystère", "Comédie"), "Comédie dramatique"),
            (("Comédie", "Thriller", "Crime", "Mystère"), "Thriller"),
            (("Familial",), "Films pour enfants"),
        ]
        for genres, expected_folder in cases:
            assert _map_genre_to_folder(get_priority_genre(genres)) == expected_folder


class TestM1MinorCrossSeedPurge:
    def test_cross_seed_counts_shared_hardlink_once(self, tmp_path: Path, monkeypatch):
        import os
        from datetime import timedelta
        from unittest.mock import MagicMock

        from sqlmodel import Session, SQLModel, create_engine

        from src.core.ports.torrent_client import ITorrentClient, TorrentInfo
        from src.infrastructure.persistence.models import HardlinkModel
        from src.services.hardlink_service import HardlinkService

        class _FakeClient(ITorrentClient):
            def __init__(self, torrents):
                self._torrents = torrents
                self.removed: list[str] = []

            def list_torrents(self):
                return self._torrents

            def remove(self, torrent_id: str) -> None:
                self.removed.append(torrent_id)

        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)
        monkeypatch.setattr("src.services.hardlink_service.get_engine", lambda: engine)

        dl = tmp_path / "downloads"
        st = tmp_path / "storage"
        dl.mkdir()
        st.mkdir()
        target = st / "Film.mkv"
        target.write_bytes(b"v")
        link = dl / "Film.mkv"
        os.link(target, link)

        from src.utils.helpers import utcnow

        now = utcnow()
        with Session(engine) as session:
            session.add(
                HardlinkModel(
                    download_path=str(link),
                    storage_path=str(target),
                    created_at=now - timedelta(days=91),
                    expires_at=now - timedelta(days=1),
                )
            )
            session.commit()

        settings = MagicMock()
        settings.downloads_dir = dl
        client = _FakeClient(
            [
                TorrentInfo("t1", "Film-A", (link,)),
                TorrentInfo("t2", "Film-B", (link,)),
            ]
        )

        result = HardlinkService(settings, client).purge_expired()
        assert client.removed == ["t1", "t2"]
        assert result.purged == 1
        assert result.freed_paths == [str(link)]


class TestM2MinorSandboxTitleWithPart:
    def test_titles_containing_partie_or_part_before_year_are_replaced(
        self, tmp_path: Path
    ):
        from sqlmodel import Session, SQLModel, create_engine

        from src.infrastructure.persistence.models import MovieModel
        from src.services.sandbox_audit import REPLACED, SandboxAuditor

        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)

        storage = tmp_path / "storage"
        sandbox = tmp_path / ".sandbox"
        storage.mkdir()
        sandbox.mkdir()

        cases = [
            (
                "Hunger Games - La Révolte, partie 2",
                2015,
                "Hunger Games - La Révolte, partie 2 (2015) FR 1080p.mkv",
            ),
            (
                "Harry Potter and the Deathly Hallows Part 2",
                2011,
                "Harry Potter and the Deathly Hallows Part 2 (2011) EN 1080p.mkv",
            ),
        ]

        with Session(engine) as session:
            for title, year, fname in cases:
                live = storage / fname
                live.write_bytes(b"live")
                session.add(MovieModel(title=title, year=year, file_path=str(live)))
            session.commit()

            auditor = SandboxAuditor(session, sandbox).prime()
            for _title, _year, fname in cases:
                sb = sandbox / fname
                sb.write_bytes(b"old")
                assert auditor.audit(sb).status == REPLACED
