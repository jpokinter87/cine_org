"""Tests du garde-fou des téléchargements inachevés (sondage + Deluge)."""

import os
from pathlib import Path

from src.core.ports.torrent_client import (
    ITorrentClient,
    TorrentClientUnavailable,
    TorrentInfo,
)
from src.services.download_guard import DownloadGuard, probe_file

EBML = bytes.fromhex("1a45dfa3")
BLOCK = 64 * 1024


def _complete_mkv(path: Path, size: int = 40 * BLOCK) -> Path:
    path.write_bytes(EBML + os.urandom(size - len(EBML)))
    return path


def _preallocated_mkv(path: Path, size: int = 40 * BLOCK) -> Path:
    """Fichier préalloué : en-tête reçu, le reste encore à zéro."""
    path.write_bytes(EBML + os.urandom(BLOCK - len(EBML)) + bytes(size - BLOCK))
    return path


class _FakeClient(ITorrentClient):
    def __init__(self, torrents=None, error=False):
        self._torrents = torrents or []
        self._error = error
        self.calls = 0

    def list_torrents(self):
        self.calls += 1
        if self._error:
            raise TorrentClientUnavailable("injoignable")
        return self._torrents

    def remove(self, torrent_id):  # pragma: no cover - inutilisé ici
        raise NotImplementedError


# --- probe_file ---------------------------------------------------------


def test_probe_complete_file(tmp_path):
    ratio, header_ok = probe_file(_complete_mkv(tmp_path / "a.mkv"))
    assert ratio == 0.0
    assert header_ok


def test_probe_preallocated_file(tmp_path):
    ratio, header_ok = probe_file(_preallocated_mkv(tmp_path / "a.mkv"))
    assert ratio > 0.9
    assert header_ok


def test_probe_missing_mkv_header(tmp_path):
    path = tmp_path / "a.mkv"
    path.write_bytes(os.urandom(40 * BLOCK))
    _, header_ok = probe_file(path)
    assert not header_ok


def test_probe_small_file_read_entirely(tmp_path):
    """Fichier plus petit que samples × bloc : lu bloc par bloc, sans erreur."""
    path = tmp_path / "a.mkv"
    path.write_bytes(EBML + os.urandom(3 * BLOCK))
    ratio, header_ok = probe_file(path)
    assert ratio == 0.0
    assert header_ok


def test_probe_mp4_has_no_header_check(tmp_path):
    path = tmp_path / "a.mp4"
    path.write_bytes(os.urandom(40 * BLOCK))
    _, header_ok = probe_file(path)
    assert header_ok


# --- DownloadGuard ------------------------------------------------------


def test_deluge_incomplete_file_is_rejected(tmp_path):
    path = _complete_mkv(tmp_path / "S01E01.mkv")
    client = _FakeClient(
        [TorrentInfo("t", "Show", files=(path,), file_progress=(0.634,))]
    )
    assert DownloadGuard(client).check(path) == "Deluge : 63 %"


def test_deluge_complete_file_is_accepted_without_probe(tmp_path):
    """Deluge à 100 % fait foi : même un contenu creux est accepté."""
    path = _preallocated_mkv(tmp_path / "S01E01.mkv")
    client = _FakeClient(
        [TorrentInfo("t", "Show", files=(path,), file_progress=(1.0,))]
    )
    assert DownloadGuard(client).check(path) is None


def test_deluge_paths_are_normalized(tmp_path):
    """Chemins Deluge et CineOrg comparés après normalisation (accents, ..)."""
    folder = tmp_path / "Séries"
    folder.mkdir()
    path = _complete_mkv(folder / "S01E01.mkv")
    deluge_path = Path(f"{tmp_path}/Séries/../Séries/S01E01.mkv")
    client = _FakeClient(
        [TorrentInfo("t", "Show", files=(deluge_path,), file_progress=(0.5,))]
    )
    assert DownloadGuard(client).check(path) == "Deluge : 50 %"


def test_file_outside_torrents_is_probed(tmp_path):
    path = _preallocated_mkv(tmp_path / "manuel.mkv")
    reason = DownloadGuard(_FakeClient([])).check(path)
    assert reason is not None
    assert reason.endswith("% de blocs vides")


def test_missing_header_reason(tmp_path):
    path = tmp_path / "manuel.mkv"
    path.write_bytes(os.urandom(40 * BLOCK))
    assert DownloadGuard(None).check(path) == "en-tête MKV absent"


def test_complete_file_outside_torrents_is_accepted(tmp_path):
    path = _complete_mkv(tmp_path / "manuel.mkv")
    assert DownloadGuard(None).check(path) is None


def test_unavailable_client_falls_back_to_probe(tmp_path):
    path = _preallocated_mkv(tmp_path / "S01E01.mkv")
    reason = DownloadGuard(_FakeClient(error=True)).check(path)
    assert reason is not None and reason.endswith("% de blocs vides")


def test_torrent_list_fetched_once(tmp_path):
    a = _complete_mkv(tmp_path / "a.mkv")
    b = _complete_mkv(tmp_path / "b.mkv")
    client = _FakeClient([])
    guard = DownloadGuard(client)
    guard.check(a)
    guard.check(b)
    assert client.calls == 1
