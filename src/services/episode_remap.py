"""
Numéros d'épisode retenus pour les saisons redécoupées (table episode_remaps).

Quand une release coupe un épisode en deux, tous les numéros suivants sont
décalés. Ce module est le point d'accès unique au numéro retenu : le nom de
fichier ne fait foi qu'en l'absence de ligne pour son chemin.
"""

from __future__ import annotations

import os
from datetime import timedelta

from src.utils.helpers import utcnow
from pathlib import Path
from typing import Optional

from loguru import logger
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from src.infrastructure.persistence.models import (
    EpisodeModel,
    EpisodeRemapModel,
    HardlinkModel,
    SeriesModel,
)


def find_remap(session, path) -> Optional[EpisodeRemapModel]:
    """Ligne de renumérotation d'un fichier, None s'il n'en a pas."""
    if not isinstance(session, Session) or not path:
        return None
    return session.exec(
        select(EpisodeRemapModel).where(EpisodeRemapModel.source_path == str(path))
    ).first()


def resolve_series_info(session, video_file) -> tuple[int, int]:
    """
    (saison, épisode) retenus pour un fichier : renumérotation enregistrée,
    sinon lecture du nom de fichier.
    """
    remap = find_remap(session, getattr(video_file, "path", None))
    if remap is not None:
        return remap.target_season, remap.target_episode
    from src.adapters.cli.helpers import _extract_series_info

    return _extract_series_info(video_file.filename or "" if video_file else "")


def _is_storage_reachable(path: Path) -> bool:
    """
    Faux si le stockage d'un fichier absent paraît démonté.

    Un point de montage vide est le premier dossier existant en remontant ; un
    fichier simplement supprimé laisse des voisins ou un parent non vide.
    """
    if path.parent.is_dir():
        return True
    folder = next((p for p in path.parents if p.is_dir()), None)
    try:
        return folder is not None and any(folder.iterdir())
    except OSError:
        return False


def _merged_file_exists(session: Session, remap: EpisodeRemapModel) -> bool:
    """Vrai si le fichier fusionné d'une partie existe (à ranger ou rangé)."""
    if remap.merged_path and Path(remap.merged_path).exists():
        return True
    if not remap.storage_path:
        return False
    if Path(remap.storage_path).exists():
        return True
    if not _is_storage_reachable(Path(remap.storage_path)):
        # Stockage démonté : ne rien conclure, tout est gardé
        return True
    # Rangé puis renommé (réassociation, renommage) : la fiche fait foi
    file_path = session.exec(
        select(EpisodeModel.file_path)
        .join(SeriesModel, SeriesModel.id == EpisodeModel.series_id)
        .where(
            SeriesModel.tvdb_id == remap.tvdb_id,
            EpisodeModel.season_number == remap.target_season,
            EpisodeModel.episode_number == remap.target_episode,
        )
    ).first()
    return bool(file_path) and Path(file_path).exists()


def merged_part_paths(session: Session) -> set[str]:
    """Parties réunies à ne pas reproposer : leur fichier fusionné existe."""
    rows = session.exec(
        select(EpisodeRemapModel).where(EpisodeRemapModel.merged_path.is_not(None))
    ).all()
    return {r.source_path for r in rows if _merged_file_exists(session, r)}


def load_merged_part_paths() -> set[str]:
    """
    Pour le scan : oublie les redécoupages caducs, puis liste les parties réunies.

    Ouvre sa propre session. Une base illisible n'empêche pas le scan.
    """
    from src.infrastructure.persistence.database import get_engine

    try:
        with Session(get_engine()) as session:
            drop_stale_remaps(session)
            return merged_part_paths(session)
    except SQLAlchemyError as exc:
        logger.warning("Parties d'épisodes réunies illisibles : {}", exc)
        return set()


def purgeable_part_paths(session: Session) -> set[str]:
    """
    Parties que la purge peut supprimer malgré leur lien unique.

    Critère strict : le fichier fusionné rangé existe au chemin enregistré.
    """
    rows = session.exec(
        select(EpisodeRemapModel).where(
            EpisodeRemapModel.merged_path.is_not(None),
            EpisodeRemapModel.storage_path.is_not(None),
        )
    ).all()
    return {r.source_path for r in rows if Path(r.storage_path).exists()}


def drop_stale_remaps(session: Session) -> set[str]:
    """
    Oublie les saisons redécoupées dont un fichier fusionné a disparu.

    Une partie encore présente dont le fichier fusionné n'existe plus rend
    toute la numérotation de sa saison caduque.

    Returns:
        Les chemins des fichiers dont la renumérotation est oubliée.
    """
    rows = session.exec(select(EpisodeRemapModel)).all()

    def _key(row: EpisodeRemapModel) -> tuple[str, int, int]:
        return str(Path(row.source_path).parent), row.tvdb_id, row.source_season

    stale = {
        _key(r)
        for r in rows
        if r.merged_path
        and Path(r.source_path).exists()
        and not _merged_file_exists(session, r)
    }
    # Saison dont plus aucun fichier n'est là : sa renumérotation s'appliquerait
    # à tort à un autre fichier arrivant plus tard au même chemin.
    present = {
        _key(r)
        for r in rows
        if os.path.lexists(r.source_path)
        or not _is_storage_reachable(Path(r.source_path))
    }
    gone = {_key(r) for r in rows} - present
    dropped = [r for r in rows if _key(r) in stale | gone]
    paths = {r.source_path for r in dropped}
    for row in dropped:
        session.delete(row)
    if dropped:
        session.commit()
        logger.warning(
            "Fichiers disparus : renumérotation oubliée pour {} fichier(s)",
            len(dropped),
        )
    return paths


def settle_merged_file(session: Session, source, destination: Path) -> None:
    """Suit les parties d'un fichier fusionné rangé ; un échec est seulement journalisé."""
    try:
        _settle_merged_file(session, source, destination)
    except Exception as exc:
        session.rollback()
        logger.warning("Suivi des parties de {} échoué : {}", source, exc)


def _settle_merged_file(session: Session, source, destination: Path) -> None:
    """
    Après le rangement d'un fichier fusionné : suit ses parties pour le seeding.

    Chaque partie reçoit une entrée ``hardlinks`` (rétention habituelle). Le
    fichier fusionné, inconnu du tracker, ne laisse pas de lien dans les
    téléchargements. Sans effet pour tout autre fichier.
    """
    parts = session.exec(
        select(EpisodeRemapModel).where(EpisodeRemapModel.merged_path == str(source))
    ).all()
    if not parts:
        return

    from src.config import Settings

    now = utcnow()
    expires = now + timedelta(days=Settings().hardlink_retention_days)
    for part in parts:
        part.storage_path = str(destination)
        session.add(part)
        known = session.exec(
            select(HardlinkModel).where(HardlinkModel.download_path == part.source_path)
        ).first()
        entry = known or HardlinkModel(
            download_path=part.source_path, storage_path="", expires_at=expires
        )
        entry.storage_path = str(destination)
        entry.expires_at = expires
        session.add(entry)

    link = Path(source)
    try:
        if (
            link.exists()
            and link != destination
            and os.path.samefile(link, destination)
        ):
            link.unlink()
    except OSError as e:
        logger.warning("Lien du fichier fusionné conservé {} : {}", link.name, e)
    if not link.exists():
        for entry in session.exec(
            select(HardlinkModel).where(HardlinkModel.download_path == str(source))
        ).all():
            session.delete(entry)
    session.commit()
