"""Versions multiples d'un film (ex. 1080p et 2160p conservées ensemble).

La version par défaut reste portée par ``MovieModel`` ; les autres vivent dans
``movie_versions``. La version par défaut est toujours la meilleure qualité
(score des doublons) : ``ensure_best_primary`` permute la fiche et une version
quand une version secondaire est meilleure.

Retirer un fichier ne l'efface jamais : il est déplacé dans ``storage/.trash``
en conservant son chemin relatif, et son symlink est supprimé.
"""

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlmodel import Session, select

from src.infrastructure.persistence.models import MovieModel, MovieVersionModel

# Champs propres à un fichier, échangés entre la fiche et une version.
_FILE_FIELDS = (
    "file_path",
    "symlink_path",
    "resolution",
    "codec_video",
    "codec_audio",
    "languages_json",
    "file_size_bytes",
)


@dataclass(frozen=True)
class FileTech:
    """Métadonnées techniques d'un fichier vidéo, au format de MovieModel."""

    resolution: str | None = None
    codec_video: str | None = None
    codec_audio: str | None = None
    languages_json: str | None = None
    file_size_bytes: int | None = None


def read_file_tech(path: Path) -> FileTech:
    """Lit les métadonnées techniques d'un fichier via mediainfo."""
    from src.adapters.parsing.mediainfo_extractor import MediaInfoExtractor

    resolved = path.resolve()
    mi = MediaInfoExtractor().extract(resolved)
    size = resolved.stat().st_size if resolved.exists() else None
    if not mi:
        return FileTech(file_size_bytes=size)
    languages = [lang.code for lang in mi.audio_languages]
    return FileTech(
        resolution=(
            f"{mi.resolution.width}x{mi.resolution.height}" if mi.resolution else None
        ),
        codec_video=mi.video_codec.name if mi.video_codec else None,
        codec_audio=mi.audio_codecs[0].name if mi.audio_codecs else None,
        languages_json=json.dumps(languages) if languages else None,
        file_size_bytes=size,
    )


def attach_version(
    session: Session,
    movie_id: int,
    file_path: Path,
    symlink_path: Path | None,
    *,
    tech: FileTech | None = None,
    tech_reader: Callable[[Path], FileTech] = read_file_tech,
) -> MovieVersionModel:
    """Rattache un fichier comme version supplémentaire d'un film (idempotent)."""
    movie = session.get(MovieModel, movie_id)
    if movie is None:
        raise ValueError(f"Film {movie_id} introuvable")
    if movie.file_path == str(file_path):
        raise ValueError(f"{file_path} est déjà la version par défaut du film")

    existing = session.exec(
        select(MovieVersionModel).where(
            MovieVersionModel.movie_id == movie_id,
            MovieVersionModel.file_path == str(file_path),
        )
    ).first()
    if existing:
        return existing

    tech = tech or tech_reader(file_path)
    version = MovieVersionModel(
        movie_id=movie_id,
        file_path=str(file_path),
        symlink_path=str(symlink_path) if symlink_path else None,
        resolution=tech.resolution,
        codec_video=tech.codec_video,
        codec_audio=tech.codec_audio,
        languages_json=tech.languages_json,
        file_size_bytes=tech.file_size_bytes,
    )
    session.add(version)
    session.commit()
    session.refresh(version)
    return version


def promote_version(session: Session, version_id: int) -> None:
    """Fait d'une version la version par défaut (échange avec la fiche)."""
    version = session.get(MovieVersionModel, version_id)
    if version is None:
        raise ValueError(f"Version {version_id} introuvable")
    movie = session.get(MovieModel, version.movie_id)
    for field in _FILE_FIELDS:
        movie_value = getattr(movie, field)
        setattr(movie, field, getattr(version, field))
        setattr(version, field, movie_value)
    # L'empreinte décrivait l'ancien fichier par défaut.
    movie.file_hash = None
    session.add(movie)
    session.add(version)
    session.commit()


def ensure_best_primary(
    session: Session,
    movie_id: int,
    *,
    scorer: Callable[[Path], float] | None = None,
) -> bool:
    """Promeut la meilleure version si elle bat strictement la version par défaut.

    Retourne True si la version par défaut a changé.
    """
    if scorer is None:
        from src.services.duplicate_detector import score_video_file

        scorer = score_video_file
    movie = session.get(MovieModel, movie_id)
    versions = session.exec(
        select(MovieVersionModel).where(MovieVersionModel.movie_id == movie_id)
    ).all()
    if not movie or not movie.file_path or not versions:
        return False

    best_score = scorer(Path(movie.file_path))
    best: MovieVersionModel | None = None
    for version in versions:
        if not version.file_path:
            continue
        score = scorer(Path(version.file_path))
        if score > best_score:
            best_score, best = score, version
    if best is None:
        return False
    promote_version(session, int(best.id))
    return True


def retire_file(
    file_path: Path, symlink_path: Path | None, *, storage_dir: Path
) -> Path:
    """Déplace un fichier du storage vers ``storage/.trash`` et retire son symlink.

    Retourne le chemin du fichier en corbeille. Refuse un fichier hors du
    storage et n'écrase jamais un fichier déjà présent en corbeille.
    """
    storage_dir = Path(storage_dir)
    try:
        relative = Path(file_path).resolve().relative_to(storage_dir.resolve())
    except ValueError as exc:
        raise ValueError(f"{file_path} n'est pas dans {storage_dir}") from exc
    target = storage_dir / ".trash" / relative
    if target.exists():
        raise FileExistsError(f"Déjà présent en corbeille : {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(file_path), str(target))
    if symlink_path and Path(symlink_path).is_symlink():
        Path(symlink_path).unlink()
    return target


def count_versions_by_movie(session: Session) -> dict[int, int]:
    """Nombre total de versions (par défaut comprise) des films qui en ont plusieurs."""
    counts: dict[int, int] = {}
    for movie_id in session.exec(select(MovieVersionModel.movie_id)).all():
        counts[movie_id] = counts.get(movie_id, 1) + 1
    return counts
