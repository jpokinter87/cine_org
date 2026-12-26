"""
Service de gestion des hardlinks de seeding BitTorrent.

Gère la rotation des hardlinks créés dans downloads/ après transfert :
purge des hardlinks expirés, nettoyage des dossiers vides,
statistiques et listing.
"""

import os
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime

from src.utils.helpers import utcnow
from pathlib import Path
from typing import Optional

from loguru import logger
from sqlmodel import Session, select

from src.config import Settings
from src.core.ports.torrent_client import (
    ITorrentClient,
    TorrentClientUnavailable,
    TorrentInfo,
)
from src.infrastructure.persistence.database import get_engine
from src.infrastructure.persistence.models import HardlinkModel
from src.services.episode_remap import purgeable_part_paths

# Extensions autorisées lors du nettoyage automatique des résidus non-vidéo
# (évite d'effacer des téléchargements en cours .part/.!qB ou des archives)
_RESIDUAL_EXTENSIONS = frozenset(
    {
        ".nfo",
        ".txt",
        ".jpg",
        ".jpeg",
        ".png",
        ".sfv",
        ".srr",
        ".srs",
        ".srt",
        ".sub",
        ".idx",
        ".ass",
        ".ssa",
        ".url",
    }
)


def _norm(path) -> str:
    """Chemin normalisé (NFC + normpath) pour comparer Deluge et la base."""
    return unicodedata.normalize("NFC", os.path.normpath(str(path)))


def _inode_key(path: Path) -> Optional[tuple[int, int]]:
    """Retourne (st_dev, st_ino) si le chemin existe sur disque, sinon None."""
    try:
        st = path.lstat()
        return (st.st_dev, st.st_ino)
    except OSError:
        return None


@dataclass
class PurgeResult:
    """Résultat d'une opération de purge."""

    purged: int = 0
    errors: list[str] = field(default_factory=list)
    freed_paths: list[str] = field(default_factory=list)
    residuals_removed: int = 0
    # Purge pilotée par le client BitTorrent
    removed_torrents: list[str] = field(default_factory=list)
    deferred: list[tuple[str, int]] = field(default_factory=list)  # (torrent, actifs)
    blocked: list[tuple[str, str]] = field(default_factory=list)  # (torrent, raison)


@dataclass
class HardlinkInfo:
    """Information sur un hardlink actif."""

    download_path: str
    storage_path: str
    created_at: datetime
    expires_at: datetime
    days_remaining: int
    file_exists: bool


@dataclass
class HardlinkStats:
    """Statistiques des hardlinks."""

    total_active: int = 0
    total_expired: int = 0
    total_entries: int = 0


class HardlinkService:
    """Service de gestion et rotation des hardlinks de seeding."""

    def __init__(
        self, settings: Settings, torrent_client: Optional[ITorrentClient] = None
    ):
        self._settings = settings
        self._torrent_client = torrent_client
        self._merged_parts: set[str] = set()

    def purge_expired(
        self, force_all: bool = False, dry_run: bool = False
    ) -> PurgeResult:
        """
        Purge les hardlinks expirés (ou tous si force_all).

        Le fichier dans storage/ reste intact. Avec un client BitTorrent, le
        torrent est retiré avec ses données quand tous ses fichiers suivis ont
        expiré (reporté sinon, bloqué s'il contient une copie unique) ; un
        client injoignable annule la purge. Sans client, ou pour une entrée
        dont le torrent n'est plus chargé, seul le hardlink downloads/ est
        supprimé et les dossiers parents vides sont nettoyés.
        """
        result = PurgeResult()
        now = utcnow()

        with Session(get_engine()) as session:
            # Parties d'épisode réunies : leur contenu vit dans le fichier fusionné
            self._merged_parts = {_norm(p) for p in purgeable_part_paths(session)}
            all_hardlinks = list(session.exec(select(HardlinkModel)).all())
            expired = [h for h in all_hardlinks if force_all or h.expires_at < now]
            if not expired:
                return result

            if self._torrent_client is None:
                for hardlink in expired:
                    self._unlink_entry(session, hardlink, result, dry_run)
            else:
                try:
                    torrents = self._torrent_client.list_torrents()
                except TorrentClientUnavailable as e:
                    result.errors.append(str(e))
                    return result
                self._purge_with_client(
                    session, all_hardlinks, expired, torrents, result, dry_run
                )

            if not dry_run:
                session.commit()

        return result

    def _purge_with_client(
        self,
        session: Session,
        all_hardlinks: list[HardlinkModel],
        expired: list[HardlinkModel],
        torrents: list[TorrentInfo],
        result: PurgeResult,
        dry_run: bool,
    ) -> None:
        """Retire, reporte ou bloque chaque torrent concerné par une entrée expirée."""
        by_file: dict[str, list[TorrentInfo]] = {}
        by_inode: dict[tuple[int, int], list[TorrentInfo]] = {}
        for t in torrents:
            for f in t.files:
                by_file.setdefault(_norm(f), []).append(t)
                ino = _inode_key(f)
                if ino is not None:
                    by_inode.setdefault(ino, []).append(t)

        tracked: dict[str, list[HardlinkModel]] = {}
        for h in all_hardlinks:
            tracked.setdefault(_norm(h.download_path), []).append(h)
        expired_ids = {h.id for h in expired}

        handled: set[str] = set()
        purged_ids: set[int] = set()
        for hardlink in expired:
            matched_torrents = by_file.get(_norm(hardlink.download_path))
            if not matched_torrents:
                ino = _inode_key(Path(hardlink.download_path))
                if ino is not None:
                    matched_torrents = by_inode.get(ino)
            if not matched_torrents:
                if hardlink.id in purged_ids:
                    continue
                self._unlink_entry(session, hardlink, result, dry_run)
                if not dry_run:
                    session.commit()
                if hardlink.id is not None:
                    purged_ids.add(hardlink.id)
                continue

            for torrent in matched_torrents:
                if torrent.id in handled:
                    continue
                handled.add(torrent.id)

                entries: list[HardlinkModel] = []
                seen_ids: set[int] = set()
                for f in torrent.files:
                    for h in tracked.get(_norm(f), ()):
                        if h.id is not None and h.id not in seen_ids:
                            seen_ids.add(h.id)
                            entries.append(h)
                active = [h for h in entries if h.id not in expired_ids]
                if active:
                    result.deferred.append((torrent.name, len(active)))
                    continue

                blockers = self._single_copies(torrent)
                if blockers:
                    reason = "copie unique : " + ", ".join(blockers)
                    result.blocked.append((torrent.name, reason))
                    logger.warning("Torrent non retiré {} ({})", torrent.name, reason)
                    continue

                new_entries = [h for h in entries if h.id not in purged_ids]
                if not dry_run:
                    try:
                        self._torrent_client.remove(torrent.id)
                    except TorrentClientUnavailable as e:
                        result.errors.append(f"{torrent.name}: {e}")
                        continue
                    for h in new_entries:
                        session.delete(h)
                    if new_entries:
                        session.commit()
                    logger.info("Torrent retiré avec ses données : {}", torrent.name)

                for h in new_entries:
                    if h.id is not None:
                        purged_ids.add(h.id)
                result.removed_torrents.append(torrent.name)
                result.freed_paths.extend(h.download_path for h in new_entries)
                result.purged += len(new_entries)

    def _single_copies(self, torrent: TorrentInfo) -> list[str]:
        """
        Vidéos du torrent présentes sur disque sans aucun autre lien (nlink < 2).

        Le nombre de liens fait foi plutôt que `storage_path` : une
        ré-association renomme le fichier storage sans mettre l'entrée à jour.
        Exception : une partie dont le fichier fusionné est rangé.
        """
        from src.utils.constants import VIDEO_EXTENSIONS

        blockers: list[str] = []
        for path in torrent.files:
            if path.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            if _norm(path) in self._merged_parts:
                continue
            try:
                if path.exists() and path.stat().st_nlink < 2:
                    blockers.append(path.name)
            except OSError:
                # Par précaution, un fichier vidéo illisible bloque le retrait
                blockers.append(path.name)
        return blockers

    def _unlink_entry(
        self,
        session: Session,
        hardlink: HardlinkModel,
        result: PurgeResult,
        dry_run: bool,
    ) -> None:
        """Supprime le hardlink downloads/ d'une entrée, ses résidus et l'entrée DB."""
        download_path = Path(hardlink.download_path)

        # Vérifier qu'on ne supprime jamais l'unique copie physique sur disque
        if download_path.exists() and not download_path.is_symlink():
            try:
                nlink = download_path.lstat().st_nlink
            except OSError as e:
                result.errors.append(f"{download_path.name}: {e}")
                return
            if nlink < 2 and _norm(download_path) not in self._merged_parts:
                reason = f"copie unique (st_nlink={nlink})"
                result.blocked.append((download_path.name, reason))
                logger.warning("Hardlink non purgé {} ({})", download_path.name, reason)
                return

        if dry_run:
            result.freed_paths.append(hardlink.download_path)
            result.purged += 1
            return

        # Supprimer le hardlink dans downloads/
        try:
            if download_path.exists() and not download_path.is_symlink():
                os.unlink(download_path)
                logger.debug("Hardlink purgé : {}", download_path.name)
            # Fichier déjà absent : seule l'entrée DB est nettoyée
            result.freed_paths.append(hardlink.download_path)
        except OSError as e:
            result.errors.append(f"{download_path.name}: {e}")
            return

        # Nettoyage des résidus non-vidéo puis des dossiers parents vides
        result.residuals_removed += self._cleanup_empty_parents(download_path)

        session.delete(hardlink)
        result.purged += 1

    def list_active(self) -> list[HardlinkInfo]:
        """Liste les hardlinks non expirés."""
        now = utcnow()
        with Session(get_engine()) as session:
            statement = select(HardlinkModel).where(HardlinkModel.expires_at >= now)
            hardlinks = session.exec(statement).all()

            return [
                HardlinkInfo(
                    download_path=h.download_path,
                    storage_path=h.storage_path,
                    created_at=h.created_at,
                    expires_at=h.expires_at,
                    days_remaining=(h.expires_at - now).days,
                    file_exists=Path(h.download_path).exists(),
                )
                for h in hardlinks
            ]

    def get_stats(self) -> HardlinkStats:
        """Statistiques des hardlinks en DB."""
        now = utcnow()
        with Session(get_engine()) as session:
            all_hardlinks = list(session.exec(select(HardlinkModel)).all())
            active = sum(1 for h in all_hardlinks if h.expires_at >= now)
            expired = sum(1 for h in all_hardlinks if h.expires_at < now)

            return HardlinkStats(
                total_active=active,
                total_expired=expired,
                total_entries=len(all_hardlinks),
            )

    def _cleanup_empty_parents(self, file_path: Path) -> int:
        """
        Nettoie le dossier du hardlink purgé puis supprime les parents vides.

        Avant de remonter, retire les fichiers résiduels non-vidéo (ex. `.nfo`)
        qui empêchent la suppression du dossier — mais uniquement si plus aucun
        fichier vidéo ne subsiste dans l'arborescence (sinon le téléchargement
        est encore actif et on n'y touche pas).

        Retourne le nombre de fichiers résiduels supprimés.
        """
        downloads_dir = self._settings.downloads_dir
        removed = self._remove_residual_files(file_path.parent)

        current = file_path.parent
        while current != downloads_dir and current.is_relative_to(downloads_dir):
            try:
                current.rmdir()  # Échoue si non vide
                logger.debug("Dossier vide supprimé : {}", current)
                current = current.parent
            except OSError:
                break  # Dossier non vide, on s'arrête

        return removed

    def _remove_residual_files(self, directory: Path) -> int:
        """
        Supprime les fichiers non-vidéo d'un dossier de téléchargement résiduel.

        Ne fait rien si le dossier est hors de downloads/, s'il s'agit de la
        racine downloads/, ou s'il contient encore un fichier vidéo (le
        téléchargement reste alors actif). Retourne le nombre de fichiers
        supprimés.
        """
        downloads_dir = self._settings.downloads_dir
        if (
            not directory.is_dir()
            or directory == downloads_dir
            or not directory.is_relative_to(downloads_dir)
        ):
            return 0

        if self._contains_video(directory):
            return 0

        removed = 0
        # Parcours profondeur d'abord : seuls les résidus connus sont supprimés
        for entry in sorted(
            directory.rglob("*"), key=lambda p: len(p.parts), reverse=True
        ):
            try:
                if entry.is_dir():
                    if not any(entry.iterdir()):
                        entry.rmdir()
                elif entry.suffix.lower() in _RESIDUAL_EXTENSIONS:
                    entry.unlink()
                    removed += 1
                    logger.debug("Résidu non-vidéo supprimé : {}", entry.name)
            except OSError as e:
                logger.warning("Résidu non supprimé {} : {}", entry.name, e)

        return removed

    @staticmethod
    def _contains_video(directory: Path) -> bool:
        """Vrai si l'arborescence contient au moins un fichier vidéo."""
        from src.utils.constants import VIDEO_EXTENSIONS

        return any(
            entry.is_file() and entry.suffix.lower() in VIDEO_EXTENSIONS
            for entry in directory.rglob("*")
        )
