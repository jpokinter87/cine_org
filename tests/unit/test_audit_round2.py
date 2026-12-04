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
