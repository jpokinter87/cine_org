"""
Corbeille : restauration d'un élément et vidage définitif.

Seule implémentation, commune aux pages Corbeille et Maintenance.
"""

from datetime import date, datetime
from pathlib import Path

from sqlmodel import Session, select

from src.infrastructure.persistence.models import (
    EpisodeModel,
    MovieModel,
    MoviePartModel,
    MovieVersionModel,
    SeriesModel,
    TrashModel,
)


def restore_trash_item(session: Session, trash: TrashModel) -> None:
    """
    Recrée les fiches d'un élément et le retire de la corbeille.

    Un film retrouve ses parties et ses versions, une série ses épisodes. Les
    symlinks vidéo ne sont pas recréés (voir repair-links et cleanup).
    """
    meta = trash.entity_metadata

    if trash.entity_type == "movie":
        movie = MovieModel()
        _apply_metadata(movie, meta, exclude={"id", "_movie_parts", "_movie_versions"})
        session.add(movie)
        session.flush()
        for key, model_class in (
            ("_movie_parts", MoviePartModel),
            ("_movie_versions", MovieVersionModel),
        ):
            for child_meta in meta.get(key) or []:
                child = model_class()
                _apply_metadata(child, child_meta, exclude={"id", "movie_id"})
                child.movie_id = movie.id
                session.add(child)

    elif trash.entity_type == "series":
        series = SeriesModel()
        _apply_metadata(series, meta, exclude={"id"})
        session.add(series)
        session.flush()

        for ep_trash in session.exec(
            select(TrashModel).where(TrashModel.entity_type == "episode")
        ).all():
            ep_meta = ep_trash.entity_metadata
            if ep_meta.get("_series_trash_id") == trash.id:
                episode = EpisodeModel()
                _apply_metadata(episode, ep_meta, exclude={"id", "_series_trash_id"})
                episode.series_id = series.id
                session.add(episode)
                session.delete(ep_trash)

    session.delete(trash)
    session.commit()


def empty_trash_items(session: Session, file_system) -> int:
    """
    Vide la corbeille et supprime les fichiers physiques correspondants.

    Un fichier encore référencé par une fiche active est conservé. Un élément
    dont un fichier n'a pas pu être supprimé reste en corbeille.

    Returns:
        Nombre de fichiers supprimés.
    """
    active_paths: set[str] = set()
    for model_class in (MovieModel, MoviePartModel, MovieVersionModel, EpisodeModel):
        active_paths.update(
            p for p in session.exec(select(model_class.file_path)).all() if p
        )

    deleted_files = 0
    for trash in session.exec(select(TrashModel)).all():
        meta = trash.entity_metadata
        children = (meta.get("_movie_parts") or []) + (
            meta.get("_movie_versions") or []
        )
        all_removed = True
        for file_path in (m.get("file_path") for m in [meta, *children]):
            if not file_path or file_path in active_paths:
                continue
            path = Path(file_path)
            if path.exists():
                if file_system.delete(path):
                    deleted_files += 1
                else:
                    all_removed = False
        if all_removed:
            session.delete(trash)

    session.commit()
    return deleted_files


def _apply_metadata(model, meta: dict, exclude: set[str] | None = None) -> None:
    """Applique les métadonnées JSON sur un modèle SQLModel."""
    exclude = exclude or set()
    for col in model.__class__.__table__.columns:
        if col.name in exclude:
            continue
        if col.name in meta and meta[col.name] is not None:
            val = meta[col.name]
            # Reconvertir les dates/datetimes depuis ISO
            col_type = str(col.type)
            if "DATE" in col_type and isinstance(val, str):
                try:
                    if "T" in val or " " in val:
                        val = datetime.fromisoformat(val)
                    else:
                        val = date.fromisoformat(val)
                except ValueError:
                    pass
            setattr(model, col.name, val)
