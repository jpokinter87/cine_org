"""Tests de non-régression pour le Lot 1 de l'audit croisé (anti-perte & durcissement LAN)."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from src.adapters.file_system import FileSystemAdapter
from src.adapters.torrent.deluge_client import DelugeTorrentClient
from src.infrastructure.persistence.models import (
    EpisodeModel,
    HardlinkModel,
    MovieModel,
    MoviePartModel,
    SeriesModel,
)
from src.services.hardlink_service import HardlinkService
from src.services.sandbox_audit import MISSING, REPLACED, SandboxAuditor
from src.services.sandbox_service import SandboxService
from src.services.series_renamer import SeriesRenamer
from src.services.transferer import TransfererService
from src.web.routes.config import _build_field_data, _write_env
from src.web.routes.library.player import _launch_ssh


class TestSandboxFailClosedAndParts:
    def test_delete_files_refuses_when_auditor_raises(self, tmp_path: Path):
        storage = tmp_path / "storage"
        sandbox = tmp_path / ".sandbox"
        downloads = tmp_path / "downloads"
        storage.mkdir()
        downloads.mkdir()
        f = sandbox / "orphans" / "Films" / "unique.mkv"
        f.parent.mkdir(parents=True)
        f.write_bytes(b"precious")

        broken_auditor = MagicMock()
        broken_auditor.audit.side_effect = RuntimeError("DB locked")
        svc = SandboxService(sandbox, storage, downloads, auditor=broken_auditor)

        report = svc.delete_files([f])

        assert report.deleted == 0
        assert len(report.refused) == 1
        assert f.exists()

    def test_reinject_refuses_sandbox_root_directory(self, tmp_path: Path):
        storage = tmp_path / "storage"
        sandbox = tmp_path / ".sandbox"
        downloads = tmp_path / "downloads"
        storage.mkdir()
        sandbox.mkdir()
        downloads.mkdir()
        (sandbox / "keep.mkv").write_bytes(b"x")

        svc = SandboxService(sandbox, storage, downloads)
        moved = svc.reinject_files([sandbox])

        assert moved == 0
        assert sandbox.exists()
        assert (sandbox / "keep.mkv").exists()

    def test_sandbox_orphans_does_not_overwrite_collision(self, tmp_path: Path):
        storage = tmp_path / "storage"
        sandbox = tmp_path / ".sandbox"
        downloads = tmp_path / "downloads"
        storage.mkdir()
        downloads.mkdir()
        existing = sandbox / "orphans" / "Films" / "dup.mkv"
        existing.parent.mkdir(parents=True)
        existing.write_bytes(b"first")

        src = storage / "Films" / "dup.mkv"
        src.parent.mkdir(parents=True)
        src.write_bytes(b"second")

        svc = SandboxService(sandbox, storage, downloads)
        assert svc.sandbox_orphans([src]) == 1
        assert existing.read_bytes() == b"first"
        assert (sandbox / "orphans" / "Films" / "dup (1).mkv").read_bytes() == b"second"

    def test_sandbox_auditor_does_not_mark_part2_replaced_by_part1(
        self, tmp_path: Path
    ):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)

        storage = tmp_path / "storage"
        sandbox = tmp_path / ".sandbox"
        storage.mkdir()
        sandbox.mkdir()

        part1 = storage / "Films" / "Nymphomaniac (2013) Partie 1.mkv"
        part1.parent.mkdir(parents=True)
        part1.write_bytes(b"part1")

        part2_sandbox = sandbox / "Films" / "Nymphomaniac (2013) Partie 2.mkv"
        part2_sandbox.parent.mkdir(parents=True)
        part2_sandbox.write_bytes(b"part2")

        with Session(engine) as session:
            movie = MovieModel(
                title="Nymphomaniac",
                year=2013,
                file_path=str(part1),
            )
            session.add(movie)
            session.commit()

            auditor = SandboxAuditor(session, sandbox).prime()
            res = auditor.audit(part2_sandbox)
            assert res.status == MISSING

            # En revanche, si Partie 2 existe dans MoviePartModel, c'est bien REPLACED
            part2_storage = storage / "Films" / "Nymphomaniac (2013) Partie 2.mkv"
            part2_storage.write_bytes(b"part2-live")
            session.add(
                MoviePartModel(
                    movie_id=movie.id,
                    part_number=2,
                    file_path=str(part2_storage),
                )
            )
            session.commit()

            auditor2 = SandboxAuditor(session, sandbox).prime()
            res2 = auditor2.audit(part2_sandbox)
            assert res2.status == REPLACED


class TestHardlinkAndDelugeSafety:
    def test_unlink_entry_blocks_single_copy_without_hardlink(
        self, tmp_path: Path, monkeypatch
    ):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)
        monkeypatch.setattr("src.services.hardlink_service.get_engine", lambda: engine)

        downloads = tmp_path / "downloads" / "Films"
        downloads.mkdir(parents=True)
        sole_copy = downloads / "Sole.Movie.2024.mkv"
        sole_copy.write_bytes(b"only-copy")
        assert sole_copy.stat().st_nlink == 1

        settings = MagicMock()
        settings.downloads_dir = tmp_path / "downloads"
        settings.hardlink_retention_days = 30

        from src.utils.helpers import utcnow

        now = utcnow()
        with Session(engine) as session:
            session.add(
                HardlinkModel(
                    download_path=str(sole_copy),
                    storage_path=str(tmp_path / "storage" / "moved.mkv"),
                    created_at=now - timedelta(days=40),
                    expires_at=now - timedelta(days=10),
                )
            )
            session.commit()

        result = HardlinkService(settings).purge_expired()
        assert result.purged == 0
        assert len(result.blocked) == 1
        assert sole_copy.exists()

    def test_residual_cleanup_preserves_in_progress_part_files(
        self, tmp_path: Path, monkeypatch
    ):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)
        monkeypatch.setattr("src.services.hardlink_service.get_engine", lambda: engine)

        downloads = tmp_path / "downloads"
        cat_dir = downloads / "Films"
        cat_dir.mkdir(parents=True)
        storage = tmp_path / "storage"
        storage.mkdir()

        sfile = storage / "done.mkv"
        sfile.write_bytes(b"data")
        dfile = cat_dir / "done.mkv"
        os.link(sfile, dfile)
        in_progress = cat_dir / "other_download.mkv.part"
        in_progress.write_bytes(b"downloading")
        nfo = cat_dir / "done.nfo"
        nfo.write_text("nfo")

        settings = MagicMock()
        settings.downloads_dir = downloads
        settings.hardlink_retention_days = 30

        from src.utils.helpers import utcnow

        now = utcnow()
        with Session(engine) as session:
            session.add(
                HardlinkModel(
                    download_path=str(dfile),
                    storage_path=str(sfile),
                    created_at=now - timedelta(days=40),
                    expires_at=now - timedelta(days=10),
                )
            )
            session.commit()

        result = HardlinkService(settings).purge_expired()
        assert result.purged == 1
        assert not nfo.exists()
        assert in_progress.exists()
        assert cat_dir.exists()

    def test_deluge_client_disconnects_on_error(self):
        fake_rpc = MagicMock()
        fake_rpc.call.side_effect = RuntimeError("boom")
        client = DelugeTorrentClient(lambda: fake_rpc)

        with pytest.raises(Exception):
            client.list_torrents()

        fake_rpc.disconnect.assert_called_once()


class TestTransferRollbackAndSeriesRenamer:
    def test_transfer_rollback_restores_source_without_seeding_hardlink(
        self, tmp_path: Path, monkeypatch
    ):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)
        monkeypatch.setattr(
            "src.infrastructure.persistence.database.get_engine", lambda: engine
        )

        downloads = tmp_path / "downloads"
        storage = tmp_path / "storage"
        video = tmp_path / "video"
        downloads.mkdir()
        storage.mkdir()
        video.mkdir()

        src = downloads / "movie.mkv"
        src.write_bytes(b"movie-data")
        dest = storage / "Films" / "movie.mkv"

        fs = FileSystemAdapter()
        transferer = TransfererService(fs, fs, storage, video)
        with patch.object(
            transferer, "_create_mirror_symlink", side_effect=OSError("symlink denied")
        ):
            res = transferer.transfer_file(src, dest, create_symlink=True)

        assert res.success is False
        assert src.exists()
        assert not dest.exists()
        with Session(engine) as session:
            assert session.exec(select(HardlinkModel)).all() == []

    def test_series_renamer_refuses_to_rename_non_season_parent(self, tmp_path: Path):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)

        letter_dir = tmp_path / "storage" / "Series" / "TV" / "F"
        show_dir = letter_dir / "OldShow"
        show_dir.mkdir(parents=True)
        ep_file = show_dir / "OldShow - S01E01.mkv"
        ep_file.write_bytes(b"ep")

        with Session(engine) as session:
            series = SeriesModel(title="NewShow", year=2024)
            session.add(series)
            session.commit()
            session.refresh(series)
            ep = EpisodeModel(
                series_id=series.id,
                season_number=1,
                episode_number=1,
                title="Pilot",
                file_path=str(ep_file),
            )
            session.add(ep)
            session.commit()

            extractor = MagicMock()
            extractor.extract.return_value = None
            renamer = SeriesRenamer(session, extractor)
            renamer.rename_series(series.id, dry_run=False)

        # Le dossier lettre F/ ne doit JAMAIS avoir été renommé en "NewShow (2024)"
        assert letter_dir.exists()
        assert not (letter_dir.parent / "NewShow (2024)").exists()


class TestLanHardening:
    def test_launch_ssh_quotes_filename_and_rejects_option_injection(
        self, tmp_path: Path
    ):
        evil_file = tmp_path / 'Film $(id) "test".mkv'
        evil_file.write_bytes(b"x")

        with pytest.raises(ValueError):
            _launch_ssh(
                {"ssh_user": "jp", "ssh_host": "-oProxyCommand=id", "command": "mpv"},
                evil_file,
            )

        with patch("src.web.routes.library.player.subprocess.Popen") as mock_popen:
            _launch_ssh(
                {"ssh_user": "jp", "ssh_host": "192.168.1.20", "command": "mpv"},
                evil_file,
            )
            args = mock_popen.call_args[0][0]
            assert "--" in args
            remote_cmd = args[-1]
            assert "'" in remote_cmd  # shlex.quote utilisé

    def test_write_env_rejects_newline_injection(self, tmp_path: Path, monkeypatch):
        env_file = tmp_path / ".env"
        env_file.write_text("CINEORG_LOG_LEVEL=INFO\n", encoding="utf-8")
        monkeypatch.setattr("src.web.routes.config._ENV_FILE", env_file)

        with pytest.raises(ValueError):
            _write_env({"log_level": "DEBUG\nCINEORG_DATABASE_URL=sqlite:///evil.db"})

        assert "evil.db" not in env_file.read_text(encoding="utf-8")

    def test_build_field_data_never_exposes_raw_secret_value(self):
        settings = MagicMock()
        settings.tmdb_api_key = "super_secret_tmdb_key_1234"
        settings.tvdb_api_key = "super_secret_tvdb_key_5678"
        settings.downloads_dir = Path("/tmp")
        settings.storage_dir = Path("/tmp")
        settings.video_dir = Path("/tmp")
        settings.database_url = "sqlite:///cineorg.db"
        settings.min_file_size_mb = 100
        settings.max_files_per_subdir = 50
        settings.match_score_threshold = 85
        settings.log_level = "INFO"
        settings.log_file = Path("logs/cineorg.log")
        settings.log_rotation_size = "10 MB"
        settings.log_retention_count = 5

        sections = _build_field_data(settings)
        api_fields = [f for s in sections for f in s["fields"] if f["type"] == "secret"]
        for field in api_fields:
            assert field["value"] == ""
            assert field["masked"].startswith("••••")
            assert "super_secret" not in field["masked"]
