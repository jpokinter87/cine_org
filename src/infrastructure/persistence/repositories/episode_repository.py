"""
Implementation SQLModel du repository Episode.

Implemente l'interface IEpisodeRepository pour la persistance des episodes
dans la base de donnees SQLite via SQLModel.
"""

import json
from typing import Optional

from sqlmodel import Session, select

from src.core.entities.media import Episode
from src.core.ports.repositories import IEpisodeRepository
from src.infrastructure.persistence.models import EpisodeModel


class SQLModelEpisodeRepository(IEpisodeRepository):
    """
    Repository SQLModel pour les episodes de series.

    Implemente IEpisodeRepository avec conversion bidirectionnelle
    entre l'entite Episode (domaine) et EpisodeModel (persistance).
    """

    def __init__(self, session: Session) -> None:
        """
        Initialise le repository avec une session SQLModel.

        Args :
            session : Session SQLModel active pour les operations DB
        """
        self._session = session

    def _to_entity(self, model: EpisodeModel) -> Episode:
        """
        Convertit un modele DB en entite domaine.

        Args :
            model : Le modele EpisodeModel depuis la DB

        Retourne :
            L'entite Episode correspondante
        """
        languages_list = (
            json.loads(model.languages_json) if model.languages_json else []
        )
        return Episode(
            id=str(model.id) if model.id else None,
            series_id=str(model.series_id) if model.series_id else None,
            season_number=model.season_number,
            episode_number=model.episode_number,
            episode_end=model.episode_end,
            title=model.title,
            air_date=model.air_date,
            duration_seconds=model.duration_seconds,
            overview=model.overview,
            file_path=model.file_path,
            codec_video=model.codec_video,
            codec_audio=model.codec_audio,
            resolution=model.resolution,
            languages=tuple(languages_list),
            file_size_bytes=model.file_size_bytes,
            is_extra=bool(model.is_extra),
        )

    def _to_model(self, entity: Episode) -> EpisodeModel:
        """
        Convertit une entite domaine en modele DB.

        Args :
            entity : L'entite Episode du domaine

        Retourne :
            Le modele EpisodeModel pour la persistance
        """
        model = EpisodeModel(
            series_id=int(entity.series_id) if entity.series_id else 0,
            season_number=entity.season_number,
            episode_number=entity.episode_number,
            episode_end=entity.episode_end,
            title=entity.title,
            air_date=entity.air_date,
            duration_seconds=entity.duration_seconds,
            overview=entity.overview,
            file_path=entity.file_path,
            codec_video=entity.codec_video,
            codec_audio=entity.codec_audio,
            resolution=entity.resolution,
            languages_json=json.dumps(list(entity.languages))
            if entity.languages
            else None,
            file_size_bytes=entity.file_size_bytes,
            is_extra=bool(entity.is_extra),
        )
        if entity.id:
            model.id = int(entity.id)
        return model

    def get_by_id(self, episode_id: str) -> Optional[Episode]:
        """Recupere un episode par son ID interne."""
        statement = select(EpisodeModel).where(EpisodeModel.id == int(episode_id))
        model = self._session.exec(statement).first()
        if model:
            return self._to_entity(model)
        return None

    def get_by_series(
        self,
        series_id: str,
        season: Optional[int] = None,
        episode: Optional[int] = None,
    ) -> list[Episode]:
        """
        Recupere les episodes d'une serie.

        Args :
            series_id : L'ID de la serie
            season : Filtre optionnel par numero de saison
            episode : Filtre optionnel par numero d'episode (necessite season)

        Retourne :
            Liste des episodes correspondants
        """
        statement = select(EpisodeModel).where(EpisodeModel.series_id == int(series_id))
        if season is not None:
            statement = statement.where(EpisodeModel.season_number == season)
            if episode is not None:
                statement = statement.where(EpisodeModel.episode_number == episode)
        models = self._session.exec(statement).all()
        return [self._to_entity(model) for model in models]

    def save(self, episode: Episode, commit: bool = True) -> Episode:
        """Sauvegarde un episode (insertion ou mise a jour).

        Avec ``commit=False``, l'appelant valide lui-meme la transaction.
        """
        # Nettoyage preventif des titres (caractères invisibles)
        from src.utils.helpers import clean_title

        if episode.title:
            episode.title = clean_title(episode.title)

        # Verifier si l'episode existe deja par ID
        existing = None
        if episode.id:
            existing = self._session.get(EpisodeModel, int(episode.id))

        if existing:
            # Mise a jour
            from datetime import datetime

            if episode.series_id is not None:
                existing.series_id = int(episode.series_id)
            existing.season_number = episode.season_number
            existing.episode_number = episode.episode_number
            existing.episode_end = episode.episode_end
            existing.is_extra = bool(episode.is_extra)
            existing.title = episode.title
            existing.air_date = episode.air_date
            existing.duration_seconds = episode.duration_seconds
            existing.overview = episode.overview
            if episode.file_path is not None:
                existing.file_path = episode.file_path
            if episode.codec_video is not None:
                existing.codec_video = episode.codec_video
            if episode.codec_audio is not None:
                existing.codec_audio = episode.codec_audio
            if episode.resolution is not None:
                existing.resolution = episode.resolution
            if episode.languages:
                existing.languages_json = json.dumps(list(episode.languages))
            if episode.file_size_bytes is not None:
                existing.file_size_bytes = episode.file_size_bytes
            existing.updated_at = datetime.utcnow()
            self._session.add(existing)
            self._session.commit() if commit else self._session.flush()
            self._session.refresh(existing)
            return self._to_entity(existing)
        else:
            # Insertion
            model = self._to_model(episode)
            self._session.add(model)
            self._session.commit() if commit else self._session.flush()
            self._session.refresh(model)
            return self._to_entity(model)
