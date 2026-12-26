"""Garde-fou des téléchargements inachevés.

Un fichier en cours de téléchargement a déjà sa taille finale (préallocation du
client BitTorrent) mais son contenu est encore en grande partie à zéro. Le
transférer revient à ranger un fichier vide en bibliothèque (cas The Killing S3).

Deluge fait foi quand il connaît le fichier ; sinon (copie manuelle, Deluge
injoignable ou non configuré), on sonde le contenu.
"""

import os
from pathlib import Path
from typing import Optional

from loguru import logger

from src.core.ports.torrent_client import ITorrentClient, TorrentClientUnavailable

PROBE_SAMPLES = 64
PROBE_BLOCK = 64 * 1024
MAX_EMPTY_RATIO = 0.05
MKV_HEADER = bytes.fromhex("1a45dfa3")


def probe_file(
    path: Path, samples: int = PROBE_SAMPLES, block: int = PROBE_BLOCK
) -> tuple[float, bool]:
    """Sonde le contenu d'un fichier.

    Lit ``samples`` blocs répartis sur toute la longueur (tous les blocs si le
    fichier est plus petit) et renvoie (part des blocs entièrement nuls,
    en-tête valide). L'en-tête n'est contrôlé que pour les .mkv (EBML).
    """
    size = path.stat().st_size
    if not size:
        return 1.0, path.suffix.lower() != ".mkv"
    n_blocks = max(1, -(-size // block))
    if n_blocks <= samples:
        offsets = [i * block for i in range(n_blocks)]
    else:
        step = (n_blocks - 1) / (samples - 1)
        offsets = [round(i * step) * block for i in range(samples)]

    empty = 0
    with path.open("rb") as f:
        header = f.read(len(MKV_HEADER))
        for offset in offsets:
            f.seek(offset)
            data = f.read(block)
            if data and not data.strip(b"\0"):
                empty += 1

    header_ok = path.suffix.lower() != ".mkv" or header == MKV_HEADER
    return empty / len(offsets), header_ok


class DownloadGuard:
    """Décide si un fichier téléchargé est complet. Un garde par scan."""

    def __init__(self, torrent_client: Optional[ITorrentClient]) -> None:
        self._client = torrent_client
        self._progress: Optional[dict[str, float]] = None

    def _deluge_progress(self) -> dict[str, float]:
        """Index chemin normalisé → avancement, lu une seule fois."""
        if self._progress is None:
            self._progress = {}
            if self._client is not None:
                try:
                    for torrent in self._client.list_torrents():
                        for file, progress in zip(torrent.files, torrent.file_progress):
                            self._progress[os.path.normpath(file)] = progress
                except TorrentClientUnavailable as e:
                    logger.warning(f"{e} : contrôle des téléchargements par sondage")
        return self._progress

    def check(self, path: Path) -> Optional[str]:
        """Renvoie None si le fichier est complet, sinon le motif du rejet."""
        progress = self._deluge_progress().get(os.path.normpath(path))
        if progress is not None:
            return None if progress >= 1.0 else f"Deluge : {int(progress * 100)} %"

        try:
            empty_ratio, header_ok = probe_file(path)
        except OSError as e:
            # Déplacé ou supprimé pendant le scan : à revoir au prochain
            return f"fichier illisible ({e.strerror or e})"
        if not header_ok:
            return "en-tête MKV absent"
        if empty_ratio > MAX_EMPTY_RATIO:
            return f"{round(empty_ratio * 100)} % de blocs vides"
        return None
