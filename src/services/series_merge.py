"""Service de fusion de deux fiches séries dupliquées en une seule.

Réunifie la série via les symlinks `video/` (jamais le storage physique),
conformément aux invariants d'ingestion du projet.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from src.core.entities.media import Episode, Series
from src.core.value_objects.media_info import (
    AudioCodec,
    Language,
    MediaInfo,
    Resolution,
    VideoCodec,
)
from src.infrastructure.persistence.models import EpisodeModel


@dataclass
class EpisodeConflict:
    """Épisode présent dans les deux fiches (même saison/numéro)."""

    season_number: int
    episode_number: int
    recipient_episode_id: int
    absorbed_episode_id: int
    kept: str  # "recipient" | "absorbed"


@dataclass
class MergePreview:
    """Aperçu calculé d'une fusion, sans aucune mutation."""

    recipient_id: int
    absorbed_id: int
    recipient_title: str
    absorbed_title: str
    episodes_to_attach: int
    conflicts: list[EpisodeConflict] = field(default_factory=list)
    metadata_completed: dict[str, object] = field(default_factory=dict)
    target_series_folder: str = ""
    warnings: list[str] = field(default_factory=list)


@dataclass
class MergeResult:
    """Résultat d'une fusion effectuée."""

    recipient_id: int
    episodes_attached: int
    conflicts_resolved: int
    symlinks_regenerated: int
    absorbed_archived: bool


def build_media_info_from_episode(model: EpisodeModel) -> MediaInfo:
    """Reconstruit un MediaInfo depuis les colonnes techniques d'un EpisodeModel.

    Réplique le pattern de `video_file_repository._to_entity`. La résolution est
    stockée à plat (« 1920x1080 ») et reparsée en Resolution(width, height).
    """
    resolution = None
    if model.resolution and "x" in model.resolution:
        parts = model.resolution.split("x")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            resolution = Resolution(width=int(parts[0]), height=int(parts[1]))

    video_codec = VideoCodec(name=model.codec_video) if model.codec_video else None

    audio_codecs: tuple[AudioCodec, ...] = ()
    if model.codec_audio:
        audio_codecs = (AudioCodec(name=model.codec_audio),)

    audio_languages: tuple[Language, ...] = ()
    if model.languages_json:
        codes = json.loads(model.languages_json)
        audio_languages = tuple(Language(code=code, name=code) for code in codes)

    return MediaInfo(
        resolution=resolution,
        video_codec=video_codec,
        audio_codecs=audio_codecs,
        audio_languages=audio_languages,
        duration_seconds=model.duration_seconds,
    )


class SeriesMergeService:
    """Fusionne deux fiches séries en une seule (symlinks uniquement)."""

    def __init__(
        self,
        session,
        video_dir: Path,
        file_system,
        organizer,
        renamer,
        duplicate_detector,
        series_repo,
        episode_repo,
    ) -> None:
        self._session = session
        self._video_dir = Path(video_dir)
        self._fs = file_system
        self._organizer = organizer
        self._renamer = renamer
        self._dup = duplicate_detector
        self._series_repo = series_repo
        self._episode_repo = episode_repo

    # Champs de métadonnées complétables (on ne touche jamais au titre du récipiendaire)
    _FILLABLE_FIELDS = (
        "tvdb_id",
        "tmdb_id",
        "imdb_id",
        "year",
        "overview",
        "poster_path",
        "director",
        "genres_json",
        "cast_json",
        "vote_average",
        "vote_count",
        "imdb_rating",
        "imdb_votes",
    )

    def _load_models(self, recipient_id, absorbed_id):
        """Charge les deux modèles SeriesModel depuis la DB et valide la requête."""
        from src.infrastructure.persistence.models import SeriesModel

        recipient = self._session.get(SeriesModel, recipient_id)
        absorbed = self._session.get(SeriesModel, absorbed_id)
        if recipient is None or absorbed is None:
            raise ValueError("Fiche série introuvable.")
        if recipient_id == absorbed_id:
            raise ValueError("Impossible de fusionner une fiche avec elle-même.")
        return recipient, absorbed

    def _episodes_of(self, series_id):
        """Retourne tous les EpisodeModel d'une série."""
        from sqlmodel import select
        from src.infrastructure.persistence.models import EpisodeModel

        return list(
            self._session.exec(
                select(EpisodeModel).where(EpisodeModel.series_id == series_id)
            ).all()
        )

    def _compute_metadata_completion(self, recipient, absorbed):
        """Retourne les champs que l'absorbée apporte et le récipiendaire n'a pas."""
        completed = {}
        for fieldname in self._FILLABLE_FIELDS:
            current = getattr(recipient, fieldname)
            incoming = getattr(absorbed, fieldname)
            if (current is None or current == "") and incoming not in (None, ""):
                completed[fieldname] = incoming
        return completed

    def _compute_warnings(self, recipient, absorbed):
        """Retourne les avertissements sur des incohérences entre les deux fiches."""
        warnings = []
        if (
            recipient.tmdb_id
            and absorbed.tmdb_id
            and recipient.tmdb_id != absorbed.tmdb_id
        ):
            warnings.append(
                "Les deux fiches ont des tmdb_id différents — vérifiez qu'il "
                "s'agit bien de la même série."
            )
        if recipient.year and absorbed.year and recipient.year != absorbed.year:
            warnings.append("Les deux fiches ont des années différentes.")
        return warnings

    def _detect_conflicts(self, recipient_eps, absorbed_eps):
        """Détecte les épisodes en conflit (même saison, même statut extra, plages qui se chevauchent).

        Note : plusieurs épisodes absorbés peuvent entrer en conflit avec le même
        épisode récipiendaire (doublons internes dans la fiche absorbée). Les
        conflits sont regroupés par épisode récipiendaire afin qu'une seule copie
        gagnante (la meilleure entre le récipiendaire et toutes les copies
        absorbées) soit conservée, les autres étant marquées perdantes.
        """
        grouped: dict[int, tuple[object, list]] = {}
        for ep in absorbed_eps:
            ep_end = ep.episode_end or ep.episode_number
            ep_extra = bool(getattr(ep, "is_extra", False))
            match = None
            for rec in recipient_eps:
                if rec.season_number != ep.season_number:
                    continue
                if bool(getattr(rec, "is_extra", False)) != ep_extra:
                    continue
                rec_end = rec.episode_end or rec.episode_number
                if rec.episode_number <= ep_end and ep.episode_number <= rec_end:
                    match = rec
                    break
            if match is not None:
                entry = grouped.setdefault(match.id, (match, []))
                entry[1].append(ep)

        conflicts = []
        for match, eps in grouped.values():
            best = match
            for ep in eps:
                if self._pick_better(best, ep) == "absorbed":
                    best = ep
            for ep in eps:
                kept = "absorbed" if best.id == ep.id else "recipient"
                conflicts.append(
                    EpisodeConflict(
                        season_number=ep.season_number,
                        episode_number=ep.episode_number,
                        recipient_episode_id=match.id,
                        absorbed_episode_id=ep.id,
                        kept=kept,
                    )
                )
        return conflicts

    def _pick_better(self, recipient_ep, absorbed_ep):
        """Choisit l'épisode de meilleure qualité (conserve le récipiendaire en cas d'égalité)."""
        from src.services.transferer import ExistingFileInfo

        def info(model):
            return ExistingFileInfo(
                path=Path(model.file_path or ""),
                size_bytes=model.file_size_bytes or 0,
                resolution=model.resolution,
                video_codec=model.codec_video,
                audio_codec=model.codec_audio,
                duration_seconds=model.duration_seconds,
            )

        comparison = self._dup.compare_quality(
            existing_files=[info(recipient_ep)], new_file=info(absorbed_ep)
        )
        # À égalité de score (ou métadonnées absentes), privilégier la fiche récipiendaire
        if comparison.new_score <= comparison.existing_score:
            return "recipient"
        return "absorbed" if comparison.recommended == "new" else "recipient"

    def _serialize_series(self, model) -> str:
        """Sérialise un SeriesModel en JSON (pour archivage corbeille).

        Les dates sont écrites au format ISO 8601, comme dans `delete.py`.
        """
        data = {}
        for col in model.__table__.columns:
            value = getattr(model, col.name)
            if value is not None and hasattr(value, "isoformat"):
                value = value.isoformat()
            data[col.name] = value
        return json.dumps(data, ensure_ascii=False)

    def _archive_series(self, absorbed) -> None:
        """Archive la fiche absorbée dans la corbeille avant suppression."""
        from src.infrastructure.persistence.models import TrashModel

        self._session.add(
            TrashModel(
                entity_type="series",
                original_id=absorbed.id,
                metadata_json=self._serialize_series(absorbed),
                deletion_reason="merge",
            )
        )

    def _apply_metadata_completion(self, recipient, completed) -> None:
        """Applique sur le récipiendaire les champs complétés depuis l'absorbée."""
        from datetime import datetime

        for fieldname, value in completed.items():
            setattr(recipient, fieldname, value)
        recipient.updated_at = datetime.utcnow()

    def _regenerate_for_episode(self, recipient_entity, ep_model) -> int:
        """Régénère le symlink d'un épisode ; retourne 1 si créé, 0 sinon."""
        from datetime import datetime

        from sqlmodel import select

        from src.infrastructure.persistence.models import VideoFileModel

        if not ep_model.file_path:
            return 0
        storage_path = Path(ep_model.file_path)
        if not storage_path.exists():
            return 0
        old_link = Path(ep_model.symlink_path) if ep_model.symlink_path else None
        if old_link is not None:
            self._fs.remove_symlink(old_link)
        ep_entity = self._episode_repo._to_entity(ep_model)
        media_info = build_media_info_from_episode(ep_model)
        new_link = self.regenerate_symlink(
            recipient_entity, ep_entity, media_info, storage_path
        )
        ep_model.symlink_path = str(new_link)
        ep_model.updated_at = datetime.utcnow()
        # Synchroniser également VideoFileModel.symlink_path pour éviter les orphelins
        vf = self._session.exec(
            select(VideoFileModel).where(VideoFileModel.path == str(storage_path))
        ).first()
        if vf is not None:
            vf.symlink_path = str(new_link)
            self._session.add(vf)
        return 1

    def _cleanup_empty_dirs(self, dirs) -> None:
        """Supprime les dossiers de symlinks devenus vides (et leurs parents vides).

        Remonte jusqu'au répertoire `video/` racine, sans jamais le supprimer.
        `rmdir()` ne supprime qu'un dossier vide : aucun média n'est touché — dès
        qu'un dossier n'est pas vide, on s'arrête pour cette branche.
        """
        video_root = self._video_dir.resolve()
        for start in dirs:
            current = start
            while video_root in current.parents:
                try:
                    current.rmdir()
                except OSError:
                    break  # dossier non vide (ou inexistant) → on s'arrête
                current = current.parent

    def _resolve_conflicts(
        self, conflicts, recipient_eps, absorbed_eps, recipient_id
    ) -> tuple[int, list[Path]]:
        """Conserve la meilleure version de chaque conflit, supprime le perdant en DB.

        Retourne (nombre de conflits résolus, liste des symlinks perdants à retirer
        sur disque APRÈS validation/flush DB pour éviter toute désynchronisation).
        """
        recipient_by_id = {e.id: e for e in recipient_eps}
        absorbed_by_id = {e.id: e for e in absorbed_eps}
        deleted_ids: set[int] = set()
        symlinks_to_remove: list[Path] = []
        resolved = 0
        for c in conflicts:
            if c.kept == "absorbed":
                loser = recipient_by_id.get(c.recipient_episode_id)
                keeper = absorbed_by_id.get(c.absorbed_episode_id)
                if keeper is not None:
                    keeper.series_id = recipient_id
            else:  # "recipient"
                loser = absorbed_by_id.get(c.absorbed_episode_id)
            if loser is not None and loser.id not in deleted_ids:
                deleted_ids.add(loser.id)
                if loser.symlink_path:
                    symlinks_to_remove.append(Path(loser.symlink_path))
                self._session.delete(loser)
            resolved += 1
        self._session.flush()
        return resolved, symlinks_to_remove

    def merge(self, recipient_id, absorbed_id) -> MergeResult:
        """Fusionne la fiche absorbée dans la fiche récipiendaire.

        Rattache les épisodes, complète les métadonnées, vérifie la cohérence
        DB/FK avant toute mutation disque, puis régénère les symlinks sous le
        dossier canonique. Le storage physique n'est jamais modifié.
        """
        recipient, absorbed = self._load_models(recipient_id, absorbed_id)
        recipient_eps = self._episodes_of(recipient_id)
        absorbed_eps = self._episodes_of(absorbed_id)
        conflicts = self._detect_conflicts(recipient_eps, absorbed_eps)
        conflict_absorbed_ids = {c.absorbed_episode_id for c in conflicts}

        # 1. Compléter les métadonnées de R
        self._apply_metadata_completion(
            recipient, self._compute_metadata_completion(recipient, absorbed)
        )

        # 2. Résoudre les conflits en DB (garde la meilleure qualité)
        resolved, loser_symlinks = self._resolve_conflicts(
            conflicts, recipient_eps, absorbed_eps, recipient_id
        )

        # 3. Rattacher TOUS les épisodes de A non traités comme conflit (par id)
        attached = 0
        for ep in absorbed_eps:
            if ep.id in conflict_absorbed_ids:
                continue
            ep.series_id = recipient_id
            attached += 1

        # Mémoriser les dossiers des anciens symlinks (avant régénération) pour
        # nettoyer ensuite ceux qui se retrouvent vides.
        old_dirs = {
            Path(ep.symlink_path).parent
            for ep in recipient_eps + absorbed_eps
            if ep.symlink_path
        }

        # 4. Archiver puis supprimer la fiche A en DB et flusher AVANT toute
        #    mutation disque : en cas de violation FK/DB, aucun symlink n'est touché.
        self._session.flush()
        self._archive_series(absorbed)
        self._session.delete(absorbed)
        self._session.flush()

        # 5. Appliquer les suppressions/régénérations de symlinks sur disque
        for old_link in loser_symlinks:
            self._fs.remove_symlink(old_link)

        recipient_entity = self._series_repo._to_entity(recipient)
        regenerated = 0
        for ep in self._episodes_of(recipient_id):
            regenerated += self._regenerate_for_episode(recipient_entity, ep)

        self._session.commit()

        # 6. Nettoyer les dossiers de symlinks devenus vides
        self._cleanup_empty_dirs(old_dirs)

        return MergeResult(
            recipient_id=recipient_id,
            episodes_attached=attached,
            conflicts_resolved=resolved,
            symlinks_regenerated=regenerated,
            absorbed_archived=True,
        )

    def preview(self, recipient_id, absorbed_id) -> MergePreview:
        """Calcule un aperçu de la fusion sans effectuer aucune mutation.

        Args:
            recipient_id: ID de la fiche qui conserve les épisodes.
            absorbed_id: ID de la fiche à absorber.

        Retourne:
            MergePreview décrivant ce que la fusion ferait.
        """
        recipient, absorbed = self._load_models(recipient_id, absorbed_id)
        recipient_eps = self._episodes_of(recipient_id)
        absorbed_eps = self._episodes_of(absorbed_id)
        conflicts = self._detect_conflicts(recipient_eps, absorbed_eps)
        conflict_keys = {(c.season_number, c.episode_number) for c in conflicts}
        to_attach = sum(
            1
            for e in absorbed_eps
            if (e.season_number, e.episode_number) not in conflict_keys
        )
        recipient_entity = self._series_repo._to_entity(recipient)
        folder = (
            f"{recipient_entity.title} ({recipient_entity.year})"
            if recipient_entity.year
            else recipient_entity.title
        )
        return MergePreview(
            recipient_id=recipient_id,
            absorbed_id=absorbed_id,
            recipient_title=recipient.title,
            absorbed_title=absorbed.title,
            episodes_to_attach=to_attach,
            conflicts=conflicts,
            metadata_completed=self._compute_metadata_completion(recipient, absorbed),
            target_series_folder=folder,
            warnings=self._compute_warnings(recipient, absorbed),
        )

    def regenerate_symlink(
        self,
        series: Series,
        episode: Episode,
        media_info: MediaInfo,
        storage_path: Path,
    ) -> Path:
        """(Re)crée le symlink d'un épisode sous le dossier canonique de `series`.

        Le fichier physique `storage_path` n'est jamais déplacé.
        """
        dest_dir = self._organizer.get_series_video_destination(
            series, episode.season_number, self._video_dir
        )
        extension = storage_path.suffix
        filename = self._renamer.generate_series_filename(
            series=series, episode=episode, media_info=media_info, extension=extension
        )
        new_link = dest_dir / filename
        ok = self._fs.create_symlink(storage_path, new_link)
        if ok is False:
            raise OSError(f"Échec création symlink {new_link} → {storage_path}")
        return new_link
