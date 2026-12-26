"""Enregistrement en base des fiches d'un fichier réellement rangé.

La préparation d'un lot (``build_transfers_batch``) n'écrit rien : chaque
transfert porte les entités ``movie``, ou ``series`` + ``episode``. Elles ne
sont enregistrées ici qu'après le déplacement réussi du fichier, pour
qu'aucune fiche n'existe sans son fichier.

Un échec d'enregistrement n'annule jamais le déplacement : il est renvoyé à
l'appelant, qui le signale (« transféré, fiche non créée »).
"""

import json
from dataclasses import dataclass, replace
from pathlib import Path

from loguru import logger
from sqlmodel import Session, select

from src.core.entities.media import Movie
from src.infrastructure.persistence.models import (
    EpisodeModel,
    MovieModel,
    MoviePartModel,
    MovieVersionModel,
)
from src.infrastructure.persistence.repositories.episode_repository import (
    SQLModelEpisodeRepository,
)
from src.infrastructure.persistence.repositories.movie_repository import (
    SQLModelMovieRepository,
)
from src.infrastructure.persistence.repositories.series_repository import (
    SQLModelSeriesRepository,
)
from src.services.episode_remap import settle_merged_file
from src.services.movie_versions import FileTech, attach_version, ensure_best_primary
from src.services.series_year_folder import regroup_yearless_links


@dataclass(frozen=True)
class PersistOutcome:
    """Résultat de l'enregistrement d'un transfert.

    series_id : id de la série enregistrée (pour le recalcul de complétude).
    error : message si la fiche n'a pas pu être créée, sinon None.
    """

    series_id: int | None = None
    error: str | None = None


def persist_transferred(
    session: Session,
    transfer: dict,
    destination: Path,
    symlink_dest: Path | None,
) -> PersistOutcome:
    """Crée ou met à jour la fiche d'un fichier déplacé, chemins compris.

    Ne lève jamais : une erreur est journalisée et renvoyée dans le résultat,
    et la session est remise en état pour l'élément suivant du lot.
    """
    storage_str = str(destination)
    symlink_str = str(symlink_dest) if symlink_dest else None
    try:
        if transfer.get("is_series"):
            series_id = _persist_episode(session, transfer, storage_str, symlink_str)
            if transfer.get("source"):
                settle_merged_file(session, transfer["source"], destination)
            return PersistOutcome(series_id=series_id)
        _persist_movie(session, transfer, storage_str, symlink_str)
        return PersistOutcome()
    except Exception as exc:
        session.rollback()
        logger.exception(
            "Fiche non créée pour {} : {}", transfer.get("new_filename"), exc
        )
        return PersistOutcome(error=str(exc) or type(exc).__name__)


def _persist_movie_version(
    session: Session, transfer: dict, storage_str: str, symlink_str: str | None
) -> bool:
    """Rattache le fichier comme version d'une fiche existante (« Garder les deux »).

    Retourne False s'il n'y a pas de fiche à compléter (fiche normale à créer).
    """
    movie = transfer["movie"]
    existing = (
        session.exec(
            select(MovieModel).where(MovieModel.tmdb_id == movie.tmdb_id)
        ).first()
        if movie.tmdb_id
        else None
    )
    if existing is None or not existing.file_path:
        return False
    attach_version(
        session,
        int(existing.id),
        Path(storage_str),
        Path(symlink_str) if symlink_str else None,
        tech=FileTech(
            resolution=movie.resolution,
            codec_video=movie.codec_video,
            codec_audio=movie.codec_audio,
            languages_json=json.dumps(list(movie.languages))
            if movie.languages
            else None,
            file_size_bytes=movie.file_size_bytes,
        ),
    )
    _promote_best(session, int(existing.id))
    return True


def _persist_movie(
    session: Session, transfer: dict, storage_str: str, symlink_str: str | None
) -> None:
    if transfer.get("movie_version") and _persist_movie_version(
        session, transfer, storage_str, symlink_str
    ):
        return
    part_number = transfer.get("movie_part_number")
    if part_number is not None:
        _persist_movie_part(
            session, transfer["movie"], int(part_number), storage_str, symlink_str
        )
        return

    repo = SQLModelMovieRepository(session)
    # Version par défaut avant remplacement : son fichier peut rester en place
    previous = _current_primary(session, transfer["movie"], storage_str)
    saved = repo.save(replace(transfer["movie"], file_path=storage_str), commit=False)
    movie_id = int(saved.id)
    model = session.get(MovieModel, movie_id)
    model.symlink_path = symlink_str
    model.file_hash = None  # l'empreinte décrivait l'ancien fichier
    session.add(model)
    if previous is not None:
        session.add(previous)
    has_versions = _drop_replaced_versions(session, movie_id, storage_str)
    session.commit()
    if has_versions:
        _promote_best(session, movie_id)


def _persist_movie_part(
    session: Session,
    movie: Movie,
    part_number: int,
    storage_str: str,
    symlink_str: str | None,
) -> None:
    """Partie non primaire : ni chemin ni données techniques sur la fiche (Partie 1)."""
    card = replace(
        movie,
        file_path=None,
        codec_video=None,
        codec_audio=None,
        resolution=None,
        languages=(),
        file_size_bytes=None,
    )
    movie_id = int(SQLModelMovieRepository(session).save(card, commit=False).id)
    part = session.exec(
        select(MoviePartModel).where(
            MoviePartModel.movie_id == movie_id,
            MoviePartModel.part_number == part_number,
        )
    ).first() or MoviePartModel(movie_id=movie_id, part_number=part_number)
    part.file_path = storage_str
    part.symlink_path = symlink_str
    session.add(part)
    session.commit()


def _current_primary(
    session: Session, movie: Movie, storage_str: str
) -> MovieVersionModel | None:
    """
    Version à créer pour l'actuel fichier par défaut s'il survit au rangement.

    « Garder le nouveau » n'écarte que le fichier comparé. Si c'était une autre
    version, le fichier par défaut existe toujours et ne doit pas rester sans fiche.
    """
    if not movie.tmdb_id:
        return None
    current = session.exec(
        select(MovieModel).where(MovieModel.tmdb_id == movie.tmdb_id)
    ).first()
    if (
        current is None
        or not current.file_path
        or current.file_path == storage_str
        or not Path(current.file_path).exists()
    ):
        return None
    return MovieVersionModel(
        movie_id=int(current.id),
        file_path=current.file_path,
        symlink_path=current.symlink_path,
        resolution=current.resolution,
        codec_video=current.codec_video,
        codec_audio=current.codec_audio,
        languages_json=current.languages_json,
        file_size_bytes=current.file_size_bytes,
    )


def _drop_replaced_versions(session: Session, movie_id: int, storage_str: str) -> bool:
    """
    Oublie les versions dont le fichier vient d'être remplacé (chemin repris par
    la fiche, ou dossier présent et fichier absent) ; un stockage démonté ne fait rien oublier.

    Returns:
        True s'il reste au moins une version.
    """
    remaining = False
    for version in session.exec(
        select(MovieVersionModel).where(MovieVersionModel.movie_id == movie_id)
    ).all():
        path = Path(version.file_path) if version.file_path else None
        is_gone = path and path.parent.is_dir() and not path.exists()
        if is_gone or version.file_path == storage_str:
            session.delete(version)
        else:
            remaining = True
    return remaining


def _promote_best(session: Session, movie_id: int) -> None:
    """Met la meilleure version par défaut ; un échec laisse la fiche telle quelle."""
    try:
        ensure_best_primary(session, movie_id)
    except Exception as exc:
        session.rollback()
        logger.warning("Choix de la version par défaut impossible : {}", exc)


def _persist_episode(
    session: Session, transfer: dict, storage_str: str, symlink_str: str | None
) -> int:
    saved_series = SQLModelSeriesRepository(session).save(
        replace(transfer["series"]), commit=False
    )
    series_id = int(saved_series.id)

    episode_repo = SQLModelEpisodeRepository(session)
    episode = replace(
        transfer["episode"], series_id=str(series_id), file_path=storage_str
    )
    existing = episode_repo.get_by_series(
        str(series_id), season=episode.season_number, episode=episode.episode_number
    )
    if existing:
        episode.id = existing[0].id
    saved_episode = episode_repo.save(episode, commit=False)

    model = session.get(EpisodeModel, int(saved_episode.id))
    model.symlink_path = symlink_str
    session.add(model)
    session.commit()
    return series_id


def persist_transfers(
    session: Session, transfers: list[dict]
) -> tuple[set[int], list[tuple[str, str]]]:
    """Enregistre les fiches d'un lot de transferts réussis.

    Les séries touchées encore coupées entre un dossier sans année et un dossier
    avec année sont ensuite regroupées.

    Retourne les ids des séries enregistrées (recalcul de complétude) et
    la liste ``(nom de fichier, erreur)`` des fiches non créées.
    """
    series_ids: set[int] = set()
    failures: list[tuple[str, str]] = []
    for transfer in transfers:
        outcome = persist_transferred(
            session,
            transfer,
            Path(str(transfer["destination"])),
            transfer.get("symlink_destination"),
        )
        if outcome.error:
            failures.append((str(transfer.get("new_filename", "")), outcome.error))
        elif outcome.series_id is not None:
            series_ids.add(outcome.series_id)
    for series_id in series_ids:
        regroup_yearless_links(session, series_id)
    return series_ids, failures
