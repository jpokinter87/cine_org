"""N1 — Cross-seed : deux torrents partageant le même fichier → purge Deluge plante.

Le lot 1 indexe by_file en liste (cross-seeding) et commite après chaque torrent ;
le second torrent rappelle session.delete() sur une ligne déjà supprimée+commitée.
"""
import os
from datetime import datetime, timedelta
from unittest.mock import MagicMock

from sqlmodel import Session, SQLModel, create_engine, select

from src.core.ports.torrent_client import ITorrentClient, TorrentInfo
from src.infrastructure.persistence.models import HardlinkModel
from src.services.hardlink_service import HardlinkService


class Fake(ITorrentClient):
    def __init__(self, torrents):
        self.torrents, self.removed = torrents, []

    def list_torrents(self):
        return self.torrents

    def remove(self, torrent_id):
        self.removed.append(torrent_id)


def test_cross_seed_purge(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr("src.services.hardlink_service.get_engine", lambda: engine)
    dl, st = tmp_path / "downloads", tmp_path / "storage"
    dl.mkdir(); st.mkdir()
    target = st / "Film.mkv"; target.write_bytes(b"v")
    link = dl / "Film.mkv"; os.link(target, link)
    now = datetime.utcnow()
    with Session(engine) as s:
        s.add(HardlinkModel(download_path=str(link), storage_path=str(target),
                            created_at=now - timedelta(days=91),
                            expires_at=now - timedelta(days=1)))
        s.commit()
    settings = MagicMock(); settings.downloads_dir = dl
    client = Fake([TorrentInfo("t1", "Film-trackerA", (link,)),
                   TorrentInfo("t2", "Film-trackerB", (link,))])

    result = HardlinkService(settings, client).purge_expired()

    with Session(engine) as s:
        assert s.exec(select(HardlinkModel)).all() == []  # base bien nettoyée
    assert client.removed == ["t1", "t2"]
    assert len(result.freed_paths) == 1, result.freed_paths  # double comptage observé
    assert result.purged == 1, result
    with Session(engine) as s:
        assert s.exec(select(HardlinkModel)).all() == []
