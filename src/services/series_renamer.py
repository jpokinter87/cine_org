"""
Service de réalignement des fichiers d'une série sur sa fiche canonique.

Après une ré-association, le SeriesModel porte le bon titre et la bonne année
mais les fichiers restent nommés d'après l'ancienne association (dossier
« Found (2017) », titres d'épisodes du documentaire). Ce service renomme le
dossier de série (storage/ et video/), les fichiers physiques, recrée les
symlinks et met à jour les chemins en base.

Le hardlink de seeding dans downloads/ est préservé : os.rename() sur storage/
conserve l'inode, donc le hardlink reste valide.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from loguru import logger
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

from src.core.entities.media import Episode, Series
from src.core.ports.parser import IMediaInfoExtractor
from src.infrastructure.persistence.models import (
    EpisodeModel,
    EpisodeRemapModel,
    HardlinkModel,
    SeriesModel,
    VideoFileModel,
)
from src.services.renamer import generate_series_filename, sanitize_for_filesystem


@dataclass
class EpisodeRenameOutcome:
    """
    Résultat d'une tentative de renommage pour un épisode.

    ``status`` vaut "renamed", "already_canonical", "file_missing",
    "conflict" ou "error".
    """

    episode_id: int
    status: str
    old_name: Optional[str] = None
    new_name: Optional[str] = None
    reason: Optional[str] = None


_SEASON_RE = re.compile(r"^(?:saison|season)\s*\d+", re.IGNORECASE)


def _series_folder_name(series: SeriesModel) -> str:
    """Nom canonique du dossier de série : « Titre (Année) »."""
    name = sanitize_for_filesystem(series.title)
    return f"{name} ({series.year})" if series.year else name


def _to_series_entity(model: SeriesModel) -> Series:
    """Construit une entité Series pour le renamer."""
    return Series(
        id=str(model.id) if model.id is not None else None,
        tvdb_id=model.tvdb_id,
        tmdb_id=model.tmdb_id,
        title=model.title,
        original_title=model.original_title,
        year=model.year,
    )


def _to_episode_entity(model: EpisodeModel) -> Episode:
    """Construit une entité Episode pour le renamer."""
    return Episode(
        id=str(model.id) if model.id is not None else None,
        season_number=model.season_number,
        episode_number=model.episode_number,
        episode_end=model.episode_end,
        title=model.title,
        is_extra=model.is_extra,
    )


def _replace_symlink(link: Path, target: Path) -> None:
    """Pose un symlink en remplaçant l'ancien de façon atomique."""
    tmp_link = link.with_name(f".{link.name}.tmp")
    if tmp_link.is_symlink():
        tmp_link.unlink()
    tmp_link.symlink_to(target)
    os.replace(tmp_link, link)


class SeriesRenamer:
    """Renomme les fichiers d'une série selon le titre canonique de la DB."""

    def __init__(
        self,
        session: Session,
        media_info_extractor: IMediaInfoExtractor,
    ) -> None:
        self._session = session
        self._extractor = media_info_extractor

    def rename_series(
        self, series_id: int, dry_run: bool = True
    ) -> list[EpisodeRenameOutcome]:
        """
        Réaligne les fichiers d'une série sur son titre/année canoniques.

        Args:
            series_id: ID interne de la série.
            dry_run: si vrai (défaut), rien n'est écrit ni sur disque ni en base.

        Returns:
            Un résultat par épisode possédant un fichier ; liste vide si la
            série est inconnue ou n'a aucun fichier sur disque.
        """
        series = self._session.get(SeriesModel, series_id)
        if series is None:
            return []

        episodes = [
            ep
            for ep in self._session.exec(
                select(EpisodeModel)
                .where(EpisodeModel.series_id == series_id)
                .order_by(EpisodeModel.season_number, EpisodeModel.episode_number)
            ).all()
            if ep.file_path
        ]
        if not episodes:
            return []

        renamed, merged = self._plan_series_folders(series, episodes)
        moved_ids: set[int] = set()
        if not dry_run and renamed:
            error = self._apply_folder_moves(series, episodes, renamed)
            if error:
                return [
                    EpisodeRenameOutcome(
                        episode_id=ep.id,
                        status="error",
                        old_name=Path(ep.file_path).name,
                        reason=error,
                    )
                    for ep in episodes
                ]
            # Base et disque concordent déjà sur les nouveaux dossiers
            renamed = {}
            moved_ids = {ep.id for ep in episodes}

        return [
            self._rename_episode(
                series, ep, renamed, merged, dry_run, ep.id in moved_ids
            )
            for ep in episodes
        ]

    def _plan_series_folders(
        self, series: SeriesModel, episodes: list[EpisodeModel]
    ) -> tuple[dict[Path, Path], dict[Path, Path]]:
        """
        Dossiers de série à renommer (storage/ et video/), sans rien déplacer.

        Retourne deux correspondances ancien → nouveau chemin :
        - ``renamed`` : dossiers renommés d'un bloc (rien à déplacer ensuite) ;
        - ``merged`` : dossiers dont la cible existe déjà. Ils restent en place
          et leurs épisodes y seront reversés un par un, puis le dossier vidé
          est retiré (cas « The Killing (2007) (2007) »).
        """
        wanted = _series_folder_name(series)
        structural_names = {
            "tv",
            "animation",
            "mangas",
            "manga",
            "series",
            "séries",
            "documentaires",
            "series documentaires",
            "séries documentaires",
        }
        range_re = re.compile(r"^[A-Za-z0-9]{1,2}(?:-[A-Za-z0-9]{1,2})?$")
        candidates: set[Path] = set()
        for ep in episodes:
            for raw in (ep.file_path, ep.symlink_path):
                if raw:
                    # .../<Série>/<Saison XX>/<fichier>
                    season_dir = Path(raw).parent
                    if not _SEASON_RE.match(season_dir.name):
                        continue
                    series_dir = season_dir.parent
                    if series_dir.name.lower() in structural_names or range_re.match(
                        series_dir.name
                    ):
                        continue
                    candidates.add(series_dir)

        renamed: dict[Path, Path] = {}
        merged: dict[Path, Path] = {}
        for old_dir in candidates:
            if old_dir.name == wanted:
                continue
            new_dir = old_dir.with_name(wanted)
            if new_dir.exists():
                logger.info("Épisodes reversés dans le dossier existant : {}", new_dir)
                merged[old_dir] = new_dir
                continue
            if old_dir.is_dir():
                renamed[old_dir] = new_dir

        return renamed, merged

    def _follow_file(
        self, series: SeriesModel, old: Path, new: Path, new_link: Optional[Path]
    ) -> None:
        """Reporte un déplacement dans les autres tables qui citent le fichier."""
        for model in (HardlinkModel, EpisodeRemapModel):
            for row in self._session.exec(
                select(model).where(model.storage_path == str(old))
            ).all():
                row.storage_path = str(new)
                if model is EpisodeRemapModel and series.tvdb_id:
                    row.tvdb_id = series.tvdb_id
                self._session.add(row)
        for row in self._session.exec(
            select(VideoFileModel).where(VideoFileModel.path == str(old))
        ).all():
            row.path = str(new)
            row.filename = new.name
            if new_link is not None:
                row.symlink_path = str(new_link)
            self._session.add(row)

    def _apply_folder_moves(
        self,
        series: SeriesModel,
        episodes: list[EpisodeModel],
        renamed: dict[Path, Path],
    ) -> str:
        """
        Renomme les dossiers d'un bloc et fait suivre base et symlinks.

        Tout ou rien : en cas d'échec (disque ou base), les dossiers reprennent
        leur nom et la base n'est pas modifiée.

        Returns:
            Le message d'erreur, chaîne vide si tout s'est bien passé.
        """
        done: list[tuple[Path, Path]] = []
        try:
            link_dirs: set[Path] = set()
            for episode in episodes:
                old = Path(episode.file_path)
                new = self._relocate(old, renamed)
                new_link = None
                if episode.symlink_path:
                    new_link = self._relocate(Path(episode.symlink_path), renamed)
                    link_dirs.add(new_link.parent)
                    episode.symlink_path = str(new_link)
                episode.file_path = str(new)
                self._session.add(episode)
                self._follow_file(series, old, new, new_link)
            # Verrou d'écriture pris avant de toucher au disque
            self._session.flush()
            for old_dir, new_dir in renamed.items():
                old_dir.rename(new_dir)
                done.append((old_dir, new_dir))
                logger.info("Dossier série renommé : {} → {}", old_dir, new_dir.name)
            self._retarget_links(link_dirs, renamed)
            self._session.commit()
        except (OSError, SQLAlchemyError) as e:
            self._session.rollback()
            for old_dir, new_dir in reversed(done):
                try:
                    new_dir.rename(old_dir)
                except OSError as undo:
                    logger.error("Dossier {} non rétabli : {}", new_dir, undo)
            back = {new: old for old, new in renamed.items()}
            self._retarget_links(
                {self._under(d, back) for d in link_dirs}, back, best_effort=True
            )
            logger.error("Renommage de la série {} impossible : {}", series.title, e)
            return str(e)
        return ""

    @staticmethod
    def _under(path: Path, moves: dict[Path, Path]) -> Path:
        """Chemin après renommage du dossier de série qui le contient."""
        for old_dir, new_dir in moves.items():
            if path.is_relative_to(old_dir):
                return new_dir / path.relative_to(old_dir)
        return path

    def _retarget_links(
        self,
        directories: set[Path],
        moves: dict[Path, Path],
        best_effort: bool = False,
    ) -> None:
        """
        Fait suivre les symlinks dont la cible était dans un dossier renommé.

        ``best_effort`` sert au retour en arrière : un lien en échec est
        journalisé et n'empêche pas de rétablir les suivants.
        """
        for directory in directories:
            for link in list(directory.iterdir()) if directory.is_dir() else ():
                try:
                    if not link.is_symlink():
                        continue
                    target = Path(os.readlink(link))
                    moved = self._under(target, moves)
                    if moved != target:
                        _replace_symlink(link, moved)
                except OSError as e:
                    if not best_effort:
                        raise
                    logger.error("Lien {} non rétabli : {}", link, e)

    def _relocate(
        self,
        path: Path,
        moves: dict[Path, Path],
        season_folder: Optional[str] = None,
    ) -> Path:
        """
        Applique les renommages de dossiers à un chemin de fichier.

        ``season_folder`` force le dossier de saison canonique : un épisode
        dont le numéro de saison a été corrigé en base change de dossier.
        Un épisode rangé à plat (sans dossier de saison) reste dans son dossier.
        """
        if not _SEASON_RE.match(path.parent.name):
            return path
        series_dir = path.parent.parent
        new_dir = moves.get(series_dir, series_dir)
        return new_dir / (season_folder or path.parent.name) / path.name

    @staticmethod
    def _prune_empty_dir(directory: Path) -> None:
        """Retire un dossier de saison vidé par le déplacement d'un épisode."""
        try:
            if directory.is_dir() and not any(directory.iterdir()):
                directory.rmdir()
        except OSError as e:
            logger.debug("Dossier {} non supprimé : {}", directory, e)

    @staticmethod
    def _undo_move(
        current: Path,
        final: Path,
        current_symlink: Optional[Path],
        final_symlink: Optional[Path],
    ) -> None:
        """Remet un fichier et son symlink où la base les situe encore."""
        try:
            if final != current and final.exists() and not current.exists():
                final.rename(current)
            if current_symlink is None or not current.exists():
                return
            if final_symlink != current_symlink and final_symlink.is_symlink():
                if Path(os.readlink(final_symlink)) == final:
                    final_symlink.unlink()
            if current_symlink.is_symlink():
                _replace_symlink(current_symlink, current)
        except OSError as e:
            logger.error("Retour en arrière incomplet pour {} : {}", current, e)

    def _rename_episode(
        self,
        series: SeriesModel,
        episode: EpisodeModel,
        renamed: dict[Path, Path],
        merged: dict[Path, Path],
        dry_run: bool,
        is_folder_moved: bool = False,
    ) -> EpisodeRenameOutcome:
        """Renomme le fichier storage et recrée le symlink d'un épisode."""
        original = Path(episode.file_path)
        season_folder = f"Saison {episode.season_number:02d}"
        # ``renamed`` n'est rempli qu'en simulation : les dossiers n'ont pas bougé,
        # seule la destination finale est calculée.
        current = original
        targets = {**renamed, **merged}
        if not current.exists():
            return EpisodeRenameOutcome(
                episode_id=episode.id,
                status="file_missing",
                old_name=original.name,
                reason=str(current),
            )

        media_info = None
        try:
            media_info = self._extractor.extract(current)
        except Exception as e:
            logger.debug("MediaInfo échoue pour {} : {}", current, e)

        new_name = generate_series_filename(
            _to_series_entity(series),
            _to_episode_entity(episode),
            media_info,
            current.suffix,
        )
        final = self._relocate(original, targets, season_folder).with_name(new_name)

        original_symlink = Path(episode.symlink_path) if episode.symlink_path else None
        current_symlink = original_symlink
        final_symlink = (
            self._relocate(original_symlink, targets, season_folder).with_name(new_name)
            if original_symlink is not None
            else None
        )

        if final == original and final_symlink == original_symlink:
            if not dry_run:
                # Rien à déplacer, mais la série a pu changer d'identifiant TVDB
                try:
                    self._follow_file(series, original, final, final_symlink)
                    self._session.commit()
                except SQLAlchemyError as e:
                    self._session.rollback()
                    logger.error("Suivi de l'épisode {} échoué : {}", episode.id, e)
            return EpisodeRenameOutcome(
                episode_id=episode.id,
                status="renamed" if is_folder_moved else "already_canonical",
                old_name=original.name,
                new_name=new_name,
            )

        conflict = None
        if final != current and final.exists():
            conflict = "storage_target_exists"
        elif (
            final_symlink is not None
            and final_symlink != current_symlink
            and final_symlink.exists()
            and not final_symlink.samefile(current)
        ):
            # Le lien d'un autre fichier : le remplacer le rendrait introuvable
            conflict = "symlink_target_exists"
        if conflict:
            return EpisodeRenameOutcome(
                episode_id=episode.id,
                status="conflict",
                old_name=original.name,
                new_name=new_name,
                reason=conflict,
            )

        if dry_run:
            return EpisodeRenameOutcome(
                episode_id=episode.id,
                status="renamed",
                old_name=original.name,
                new_name=new_name,
            )

        try:
            if final != current:
                final.parent.mkdir(parents=True, exist_ok=True)
                current.rename(final)
            if final_symlink is not None:
                final_symlink.parent.mkdir(parents=True, exist_ok=True)
                _replace_symlink(final_symlink, final)
                episode.symlink_path = str(final_symlink)
            episode.file_path = str(final)
            self._session.add(episode)
            self._follow_file(series, original, final, final_symlink)
            self._session.commit()
        except (OSError, SQLAlchemyError) as e:
            self._session.rollback()
            self._undo_move(current, final, current_symlink, final_symlink)
            logger.error("Renommage échoué pour l'épisode {} : {}", episode.id, e)
            return EpisodeRenameOutcome(
                episode_id=episode.id,
                status="error",
                old_name=original.name,
                new_name=new_name,
                reason=str(e),
            )

        # Base et disque concordent : un ménage raté ne doit plus rien défaire
        try:
            if (
                current_symlink is not None
                and current_symlink != final_symlink
                and current_symlink.is_symlink()
            ):
                current_symlink.unlink()
        except OSError as e:
            logger.warning("Ancien lien {} non supprimé : {}", current_symlink, e)
        for left in (current, current_symlink):
            if left is not None:
                self._prune_empty_dir(left.parent)
                if left.parent.parent in merged:
                    self._prune_empty_dir(left.parent.parent)

        return EpisodeRenameOutcome(
            episode_id=episode.id,
            status="renamed",
            old_name=original.name,
            new_name=new_name,
        )
