"""Regroupe une série dont les liens sont répartis entre deux dossiers.

Les nouveaux épisodes sont toujours rangés dans « Titre (Année) ». Une série
importée avant cette convention garde ses anciens liens dans « Titre » : à
l'arrivée d'une saison, elle se retrouve coupée en deux. Ce service reverse
alors les anciens liens dans le dossier avec année.

Seuls les liens de la zone vidéo bougent, jamais les fichiers du stockage.
L'appartenance vient de la fiche (``series_id``) et non du titre : deux
séries homonymes ne sont donc jamais mélangées.
"""

import os
import re
from pathlib import Path

from loguru import logger
from sqlmodel import Session, select

from src.infrastructure.persistence.models import EpisodeModel, SeriesModel

_SEASON_RE = re.compile(r"^(?:saison|season)\s*\d+$", re.IGNORECASE)


def _series_dir(link: Path) -> Path | None:
    """Dossier de série d'un lien « Série/Saison XX/fichier », sinon None."""
    return link.parent.parent if _SEASON_RE.match(link.parent.name) else None


def _remove_if_empty(*directories: Path) -> None:
    """Retire les dossiers vides ; un dossier non vide est laissé tel quel."""
    for directory in directories:
        try:
            directory.rmdir()
        except OSError:
            pass


def regroup_yearless_links(session: Session, series_id: int) -> int:
    """Reverse les liens de « Titre » dans le dossier voisin « Titre (Année) ».

    Sans effet si l'année est inconnue ou si le dossier avec année ne contient
    aucun épisode de la série. Un lien déjà présent n'est jamais écrasé.
    Ne lève jamais : en cas d'échec, les anciens liens restent en place.

    Returns:
        Nombre de liens déplacés.
    """
    moves: list[tuple[Path, Path]] = []
    try:
        series = session.get(SeriesModel, series_id)
        if series is None or not series.year:
            return 0
        suffix = f" ({series.year})"
        episodes = [
            (episode, Path(episode.symlink_path))
            for episode in session.exec(
                select(EpisodeModel).where(EpisodeModel.series_id == series_id)
            ).all()
            if episode.symlink_path
        ]
        year_dirs = {
            directory.with_name(directory.name.removesuffix(suffix)): directory
            for _, link in episodes
            if (directory := _series_dir(link)) and directory.name.endswith(suffix)
        }

        for episode, link in episodes:
            old_dir = _series_dir(link)
            year_dir = year_dirs.get(old_dir) if old_dir else None
            if year_dir is None or not link.is_symlink():
                continue
            name = link.name
            if name.startswith(f"{old_dir.name} - "):
                name = year_dir.name + name[len(old_dir.name) :]
            new_link = year_dir / link.parent.name / name
            if os.path.lexists(new_link):
                logger.warning("Lien déjà présent, ancien lien conservé : {}", link)
                continue
            new_link.parent.mkdir(parents=True, exist_ok=True)
            new_link.symlink_to(os.readlink(link))
            moves.append((link, new_link))
            episode.symlink_path = str(new_link)
            session.add(episode)
        if not moves:
            return 0
        session.commit()
    except Exception as exc:
        session.rollback()
        for _, new_link in moves:
            try:
                new_link.unlink(missing_ok=True)
            except OSError as undo:
                logger.warning("Lien {} non retiré : {}", new_link, undo)
            _remove_if_empty(new_link.parent)
        logger.exception("Regroupement de la série {} impossible : {}", series_id, exc)
        return 0

    for link, _ in moves:
        try:
            link.unlink()
        except OSError as exc:
            logger.warning("Ancien lien non retiré {} : {}", link, exc)
        _remove_if_empty(link.parent, link.parent.parent)
    logger.info("{} : {} lien(s) regroupé(s)", series.title, len(moves))
    return len(moves)
