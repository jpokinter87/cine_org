"""« Garder les deux » sur un film : le nouveau fichier devient une version."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.web.routes.transfer import TransferProgress, _run_web_transfer


def _setup(tmp_path: Path, *, is_series: bool):
    storage, video = tmp_path / "storage", tmp_path / "video"
    s_dir = storage / "Films" / "SF"
    v_dir = video / "Films" / "SF"
    s_dir.mkdir(parents=True)
    v_dir.mkdir(parents=True)
    old = s_dir / "Gladiator (2000) MULTi HEVC 1080p.mkv"
    old.write_bytes(b"old")
    old_link = v_dir / old.name
    old_link.symlink_to(old)
    src = tmp_path / "incoming.mkv"
    src.write_bytes(b"new")

    settings = SimpleNamespace(storage_dir=storage, video_dir=video)
    transferer = MagicMock()
    transferer.transfer_file.return_value = SimpleNamespace(success=True, error=None)
    container = MagicMock()
    container.config.return_value = settings
    container.transferer_service.return_value = transferer
    transfer = {
        "source": src,
        "destination": s_dir / "Gladiator (2000) MULTi HEVC 2160p.mkv",
        "symlink_destination": v_dir / "Gladiator (2000) MULTi HEVC 2160p.mkv",
        "new_filename": "Gladiator (2000) MULTi HEVC 2160p.mkv",
        "is_series": is_series,
        "has_duplicate": True,
        "duplicate_match": SimpleNamespace(existing_dir=old_link, quality=None),
        "duplicate_resolution": "keep_both",
    }
    return container, transferer, transfer, old, old_link


def test_keep_both_film_garde_l_existant_et_marque_une_version(tmp_path):
    container, transferer, transfer, old, old_link = _setup(tmp_path, is_series=False)

    asyncio.run(
        _run_web_transfer(container, [transfer], TransferProgress(), dry_run=False)
    )

    transferer.transfer_file.assert_called_once()
    assert transfer["movie_version"] is True
    assert old.exists()
    assert old_link.is_symlink()


@pytest.mark.parametrize("dry_run", [True, False])
def test_keep_both_film_ne_sandboxe_jamais(tmp_path, dry_run):
    container, _, transfer, old, _ = _setup(tmp_path, is_series=False)

    asyncio.run(
        _run_web_transfer(container, [transfer], TransferProgress(), dry_run=dry_run)
    )

    assert old.exists()
    assert not (tmp_path / "storage" / ".sandbox").exists()
