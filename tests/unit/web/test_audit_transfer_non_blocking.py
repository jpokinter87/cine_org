"""Audit M12 : le rangement laisse la boucle asyncio répondre."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.web.routes.transfer import TransferProgress, _run_web_transfer


def test_hash_et_deplacement_hors_de_la_boucle(tmp_path):
    main = threading.get_ident()
    seen: dict[str, bool] = {}

    def check_conflict(*_args):
        seen["hash"] = threading.get_ident() != main

    def transfer_file(*_args, **_kwargs):
        seen["déplacement"] = threading.get_ident() != main
        return SimpleNamespace(success=False, conflict=None, error="stop")

    container = MagicMock()
    container.config.return_value = SimpleNamespace(
        storage_dir=tmp_path, video_dir=tmp_path
    )
    container.transferer_service.return_value = SimpleNamespace(
        check_conflict=check_conflict, transfer_file=transfer_file
    )
    source = tmp_path / "a.mkv"
    source.write_bytes(b"x")
    transfer = {"source": source, "destination": tmp_path / "b.mkv"}
    asyncio.run(_run_web_transfer(container, [transfer], TransferProgress()))
    assert seen == {"hash": True, "déplacement": True}
