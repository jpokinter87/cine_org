"""
Modeles SQLModel pour la base de donnees CineOrg.

Ces modeles representent les tables de la base de donnees SQLite.
Ils sont distincts des entites de domaine (dataclass dans core/entities/)
selon l'architecture hexagonale.

Tables:
- movies: Films avec metadonnees TMDB
- series: Series TV avec metadonnees TVDB
- episodes: Episodes de series
- video_files: Fichiers video scannes
- pending_validations: Validations en attente de confirmation utilisateur
- trash: Corbeille pour restauration (soft delete)

Les champs JSON (*_json) permettent de stocker des listes (genres, langues)
de maniere serialisee dans SQLite.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any, Optional

from sqlmodel import Field, Index, SQLModel

from src.utils.helpers import utcnow


def _read_json(raw: str, default: Any) -> Any:
    """Colonne JSON ; une valeur abîmée ne doit pas rendre la fiche illisible."""
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return default
    return value if isinstance(value, type(default)) else default


class MovieModel(SQLModel, table=True):
    """
    Modele representant un film dans la base de donnees.

    Les metadonnees proviennent de TMDB et des fichiers locaux.
    Les champs *_json stockent des listes serialisees en JSON.
    """

    __tablename__ = "movies"

    id: int | None = Field(default=None, primary_key=True)
    tmdb_id: int | None = Field(default=None, index=True)
    imdb_id: str | None = Field(default=None, index=True)
    title: str = Field(index=True)
    original_title: str | None = None
    year: int | None = None
    genres_json: str | None = None  # JSON: ["Action", "Science-Fiction"]
    duration_seconds: int | None = None
    overview: str | None = None
    poster_path: str | None = None
    file_path: str | None = Field(default=None, index=True)
    symlink_path: str | None = Field(default=None, index=True)
    file_hash: str | None = Field(default=None, index=True)
    codec_video: str | None = None
    codec_audio: str | None = None
    resolution: str | None = None  # ex: "1920x1080"
    languages_json: str | None = None  # JSON: ["fr", "en"]
    file_size_bytes: int | None = None
    vote_average: float | None = None  # Note moyenne TMDB (0-10)
    vote_count: int | None = None  # Nombre de votes sur TMDB
    imdb_rating: float | None = None  # Note moyenne IMDb (0-10)
    imdb_votes: int | None = None  # Nombre de votes sur IMDb
    director: str | None = None  # Realisateur principal
    cast_json: str | None = None  # JSON: ["Acteur 1", "Acteur 2", ...]
    collection_id: int | None = Field(default=None, index=True)  # ID collection TMDB
    collection_name: str | None = None  # Nom de la saga/collection TMDB
    watched: bool = Field(default=False, index=True)  # Film deja vu
    personal_rating: Optional[int] = Field(default=None)  # Note personnelle 1-5
    # Overrides manuels (phase 42-02) : primes sur les valeurs API
    poster_override: str | None = None  # chemin absolu vers .metadata/posters/...
    overview_override: str | None = None
    cast_override_json: str | None = None  # JSON [{"name": "...", "role": "..."}]
    preserve_overrides: bool = Field(default=False, index=True)
    created_at: datetime | None = Field(default_factory=utcnow)
    updated_at: datetime | None = Field(default_factory=utcnow)

    @property
    def genres(self) -> list[str]:
        """Retourne les genres deserialises."""
        if self.genres_json:
            return _read_json(self.genres_json, [])
        return []

    @genres.setter
    def genres(self, value: list[str]) -> None:
        """Serialise les genres en JSON."""
        self.genres_json = json.dumps(value)

    @property
    def languages(self) -> list[str]:
        """Retourne les langues deserialisees."""
        if self.languages_json:
            return _read_json(self.languages_json, [])
        return []

    @languages.setter
    def languages(self, value: list[str]) -> None:
        """Serialise les langues en JSON."""
        self.languages_json = json.dumps(value)

    @property
    def cast(self) -> list[str]:
        """Retourne les acteurs deserialises."""
        if self.cast_json:
            return _read_json(self.cast_json, [])
        return []

    @cast.setter
    def cast(self, value: list[str]) -> None:
        """Serialise les acteurs en JSON."""
        self.cast_json = json.dumps(value)

    @property
    def cast_override(self) -> list[dict[str, str]]:
        """Override manuel du casting deserialise en liste {name, role}."""
        if self.cast_override_json:
            return _read_json(self.cast_override_json, [])
        return []

    @cast_override.setter
    def cast_override(self, value: list[dict[str, str]]) -> None:
        """Serialise le casting override en JSON."""
        self.cast_override_json = json.dumps(value) if value else None


class SeriesModel(SQLModel, table=True):
    """
    Modele representant une serie TV dans la base de donnees.

    Les metadonnees proviennent de TVDB.
    """

    __tablename__ = "series"

    id: int | None = Field(default=None, primary_key=True)
    tvdb_id: int | None = Field(default=None, index=True)
    tmdb_id: int | None = Field(default=None, index=True)
    imdb_id: str | None = Field(default=None, index=True)
    title: str = Field(index=True)
    original_title: str | None = None
    year: int | None = None
    genres_json: str | None = None
    overview: str | None = None
    poster_path: str | None = None
    vote_average: float | None = None  # Note moyenne (0-10)
    vote_count: int | None = None  # Nombre de votes
    imdb_rating: float | None = None  # Note moyenne IMDb (0-10)
    imdb_votes: int | None = None  # Nombre de votes sur IMDb
    director: str | None = None  # Createur(s) / showrunner principal
    cast_json: str | None = None  # JSON: ["Acteur 1", "Acteur 2", ...]
    watched: bool = Field(default=False, index=True)  # Serie deja vue
    personal_rating: Optional[int] = Field(default=None)  # Note personnelle 1-5
    # Overrides manuels (phase 42-02) : primes sur les valeurs API
    poster_override: str | None = None
    overview_override: str | None = None
    cast_override_json: str | None = None
    preserve_overrides: bool = Field(default=False, index=True)
    # Complétude (phase série-completeness) : verdict issu de la confrontation
    # avec TVDB. None = jamais vérifié ou non vérifiable (pas de tvdb_id).
    completeness_status: str | None = Field(default=None, index=True)
    completeness_checked_at: datetime | None = None
    completeness_missing_json: str | None = None
    # Granularité de la complétude (dérivée de completeness_missing_json) :
    # True si au moins un épisode manque dans une saison détenue / au moins
    # une saison entière manque. Indexées pour le filtrage bibliothèque.
    has_missing_episodes: bool = Field(default=False, index=True)
    has_missing_seasons: bool = Field(default=False, index=True)
    created_at: datetime | None = Field(default_factory=utcnow)
    updated_at: datetime | None = Field(default_factory=utcnow)

    @property
    def genres(self) -> list[str]:
        """Retourne les genres deserialises."""
        if self.genres_json:
            return _read_json(self.genres_json, [])
        return []

    @genres.setter
    def genres(self, value: list[str]) -> None:
        """Serialise les genres en JSON."""
        self.genres_json = json.dumps(value)

    @property
    def cast(self) -> list[str]:
        """Retourne les acteurs deserialises."""
        if self.cast_json:
            return _read_json(self.cast_json, [])
        return []

    @cast.setter
    def cast(self, value: list[str]) -> None:
        """Serialise les acteurs en JSON."""
        self.cast_json = json.dumps(value)

    @property
    def cast_override(self) -> list[dict[str, str]]:
        """Override manuel du casting deserialise en liste {name, role}."""
        if self.cast_override_json:
            return _read_json(self.cast_override_json, [])
        return []

    @cast_override.setter
    def cast_override(self, value: list[dict[str, str]]) -> None:
        """Serialise le casting override en JSON."""
        self.cast_override_json = json.dumps(value) if value else None


class EpisodeModel(SQLModel, table=True):
    """
    Modele representant un episode de serie TV.

    Lie a une serie via series_id (foreign key).
    """

    __tablename__ = "episodes"
    __table_args__ = (
        Index(
            "ix_episodes_series_season_episode",
            "series_id",
            "season_number",
            "episode_number",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    series_id: int = Field(foreign_key="series.id", index=True)
    season_number: int
    episode_number: int
    # Dernier episode couvert quand le fichier en regroupe plusieurs
    # (ex. S01E01-E02 -> 2). None pour un episode simple.
    episode_end: int | None = None
    title: str
    air_date: date | None = None
    duration_seconds: int | None = None
    overview: str | None = None
    file_path: str | None = Field(default=None, index=True)
    symlink_path: str | None = Field(default=None, index=True)
    file_hash: str | None = Field(default=None, index=True)
    codec_video: str | None = None
    codec_audio: str | None = None
    resolution: str | None = None
    languages_json: str | None = None
    file_size_bytes: int | None = None
    is_extra: bool = Field(default=False, index=True)
    created_at: datetime | None = Field(default_factory=utcnow)
    updated_at: datetime | None = Field(default_factory=utcnow)

    @property
    def languages(self) -> list[str]:
        """Retourne les langues deserialisees."""
        if self.languages_json:
            return _read_json(self.languages_json, [])
        return []

    @languages.setter
    def languages(self, value: list[str]) -> None:
        """Serialise les langues en JSON."""
        self.languages_json = json.dumps(value)


class MoviePartModel(SQLModel, table=True):
    """
    Partie supplementaire d'un film multi-parties (ex. film en 2 parties).

    La Partie 1 reste portee par MovieModel (file_path/symlink_path).
    Cette table ne contient que les parties >= 2, liees au film via movie_id.
    """

    __tablename__ = "movie_parts"
    __table_args__ = (Index("ix_movie_parts_movie_part", "movie_id", "part_number"),)

    id: int | None = Field(default=None, primary_key=True)
    movie_id: int = Field(foreign_key="movies.id", index=True)
    part_number: int
    file_path: str | None = Field(default=None, index=True)
    symlink_path: str | None = Field(default=None, index=True)
    created_at: datetime | None = Field(default_factory=utcnow)


class MovieVersionModel(SQLModel, table=True):
    """
    Version supplementaire d'un film (ex. 1080p et 2160p conserves ensemble).

    La version par defaut (la meilleure qualite) reste portee par MovieModel
    (file_path/symlink_path et champs techniques). Cette table ne contient que
    les autres versions, liees au film via movie_id.
    """

    __tablename__ = "movie_versions"
    __table_args__ = (
        Index("ux_movie_versions_file", "movie_id", "file_path", unique=True),
    )

    id: int | None = Field(default=None, primary_key=True)
    movie_id: int = Field(foreign_key="movies.id", index=True)
    file_path: str | None = Field(default=None, index=True)
    symlink_path: str | None = Field(default=None, index=True)
    resolution: str | None = None  # ex: "3840x2160"
    codec_video: str | None = None
    codec_audio: str | None = None
    languages_json: str | None = None  # JSON: ["fr", "en"]
    file_size_bytes: int | None = None
    created_at: datetime | None = Field(default_factory=utcnow)


class VideoFileModel(SQLModel, table=True):
    """
    Modele representant un fichier video scanne.

    Contient les informations techniques extraites du fichier
    avant identification via API.
    """

    __tablename__ = "video_files"

    id: int | None = Field(default=None, primary_key=True)
    path: str = Field(index=True)  # Chemin du fichier physique (storage)
    symlink_path: str | None = Field(
        default=None, index=True
    )  # Chemin du symlink (video)
    filename: str
    file_hash: str | None = Field(default=None, index=True)
    size_bytes: int = 0
    codec_video: str | None = None
    codec_audio: str | None = None
    resolution_width: int | None = None
    resolution_height: int | None = None
    duration_seconds: int | None = None
    languages_json: str | None = None
    created_at: datetime | None = Field(default_factory=utcnow)
    updated_at: datetime | None = Field(default_factory=utcnow)

    @property
    def languages(self) -> list[str]:
        """Retourne les langues deserialisees."""
        if self.languages_json:
            return _read_json(self.languages_json, [])
        return []

    @languages.setter
    def languages(self, value: list[str]) -> None:
        """Serialise les langues en JSON."""
        self.languages_json = json.dumps(value)


class PendingValidationModel(SQLModel, table=True):
    """
    Modele representant une validation en attente.

    Stocke les candidats API pour un fichier video non encore
    valide (automatiquement ou manuellement).
    """

    __tablename__ = "pending_validations"

    id: int | None = Field(default=None, primary_key=True)
    video_file_id: int = Field(foreign_key="video_files.id", index=True)
    candidates_json: str | None = None  # JSON: top 5 candidats API
    auto_validated: bool = False
    validation_status: str = "pending"  # pending, validated, rejected
    selected_candidate_id: str | None = None  # tmdb_id ou tvdb_id selectionne
    created_at: datetime | None = Field(default_factory=utcnow)

    @property
    def candidates(self) -> list[dict[str, Any]]:
        """Retourne les candidats deserialises."""
        if self.candidates_json:
            return _read_json(self.candidates_json, [])
        return []

    @candidates.setter
    def candidates(self, value: list[dict[str, Any]]) -> None:
        """Serialise les candidats en JSON."""
        self.candidates_json = json.dumps(value)


class IMDbRatingModel(SQLModel, table=True):
    """
    Modele representant une note IMDb dans le cache local.

    Stocke les notes IMDb importees depuis les datasets publics.
    Permet de faire des lookups locaux sans appels API.
    """

    __tablename__ = "imdb_ratings"

    tconst: str = Field(primary_key=True)  # ID IMDb ex: "tt0499549"
    average_rating: float
    num_votes: int
    last_updated: date | None = Field(default_factory=date.today)


class TrashModel(SQLModel, table=True):
    """
    Modele representant un element dans la corbeille.

    Permet la restauration d'elements supprimes (soft delete).
    Les metadonnees completes sont serialisees en JSON.
    """

    __tablename__ = "trash"

    id: int | None = Field(default=None, primary_key=True)
    entity_type: str  # movie, series, episode, video_file
    original_id: int  # ID dans la table source avant suppression
    metadata_json: str  # Toutes les metadonnees pour restauration
    deleted_at: datetime = Field(default_factory=utcnow)
    deletion_reason: str | None = None

    @property
    def entity_metadata(self) -> dict[str, Any]:
        """Retourne les metadonnees deserialisees."""
        if self.metadata_json:
            return _read_json(self.metadata_json, {})
        return {}

    @entity_metadata.setter
    def entity_metadata(self, value: dict[str, Any]) -> None:
        """Serialise les metadonnees en JSON."""
        self.metadata_json = json.dumps(value)


class ConfirmedAssociationModel(SQLModel, table=True):
    """
    Associations TMDB confirmées manuellement par l'utilisateur.

    Permet d'exclure des résultats du scan de détection d'erreurs
    les entités dont l'association est correcte malgré les heuristiques.
    """

    __tablename__ = "confirmed_associations"

    id: int | None = Field(default=None, primary_key=True)
    entity_type: str  # "movie" | "series"
    entity_id: int = Field(index=True)
    confirmed_at: datetime = Field(default_factory=utcnow)


class SeasonOverrideModel(SQLModel, table=True):
    """
    Override manuel du nombre d'episodes d'une saison.

    Permet de gerer les cas ou le decoupage du distributeur differe du
    canon TVDB (ex: saison officielle = 4 episodes, fichier telecharge
    = 8 episodes). L'override est consulte par les filtres
    filter_by_episode_count (matching) et
    _filter_by_episode_count_compatibility (auto-validation) pour
    autoriser les episodes au-dela du canon.
    """

    __tablename__ = "season_overrides"
    __table_args__ = (
        Index(
            "ix_season_overrides_tvdb_season",
            "tvdb_id",
            "season_number",
            unique=True,
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    tvdb_id: int = Field(index=True)
    season_number: int
    episode_count: int  # Nombre declare par l'utilisateur (decoupage local)
    created_at: datetime | None = Field(default_factory=utcnow)
    updated_at: datetime | None = Field(default_factory=utcnow)


class EpisodeRemapModel(SQLModel, table=True):
    """
    Numéro d'épisode retenu pour un fichier d'une saison redécoupée.

    Une ligne par fichier source d'une saison dont un épisode était livré en
    plusieurs parties (voir services/season_split.py), plus une pour chaque
    fichier fusionné. Les parties réunies portent ``merged_path`` : elles ne
    sont plus proposées au scan tant que le fichier fusionné existe.
    """

    __tablename__ = "episode_remaps"

    id: int | None = Field(default=None, primary_key=True)
    source_path: str = Field(index=True, unique=True)
    tvdb_id: int = Field(index=True)
    source_season: int
    source_episode: int
    target_season: int
    target_episode: int
    merged_path: str | None = Field(default=None, index=True)
    # Chemin du fichier fusionné une fois rangé dans storage/
    storage_path: str | None = None
    created_at: datetime | None = Field(default_factory=utcnow)


class HardlinkModel(SQLModel, table=True):
    """
    Registre des hardlinks créés dans downloads/ pour le seeding BitTorrent.

    Après transfert, le fichier physique réside dans storage/ et un hardlink
    est créé dans downloads/ avec le nom original pour le tracker.
    Les hardlinks expirés sont purgés automatiquement par rotation.
    """

    __tablename__ = "hardlinks"

    id: int | None = Field(default=None, primary_key=True)
    download_path: str = Field(index=True)  # Chemin original dans downloads/
    storage_path: str = Field(index=True)  # Chemin renommé dans storage/
    created_at: datetime = Field(default_factory=utcnow)
    expires_at: datetime  # created_at + hardlink_retention_days


class ShareSessionModel(SQLModel, table=True):
    """État du partage Jellyfin actif (une seule ligne active à la fois)."""

    __tablename__ = "share_sessions"

    id: int | None = Field(default=None, primary_key=True)
    media_type: str  # "movie" | "series"
    media_id: int
    title: str
    folder_name: str  # nom du dossier créé sous Partage/Films ou Partage/Series
    is_active: bool = Field(default=True, index=True)
    started_at: datetime = Field(default_factory=utcnow)
    last_played_at: datetime | None = Field(default=None)
    created_at: datetime = Field(default_factory=utcnow)


class ViewerStateModel(SQLModel, table=True):
    """État personnel d'un spectateur sur un film, une série ou un épisode.

    Regroupe le statut Vu, la note personnelle (1-5), la liste « À voir »
    et la position de reprise de lecture (en secondes) par profil du foyer.
    """

    __tablename__ = "viewer_states"
    __table_args__ = (
        Index(
            "ux_viewer_states_key",
            "viewer_name",
            "entity_type",
            "entity_id",
            unique=True,
        ),
        Index("ix_viewer_states_watchlist", "viewer_name", "in_watchlist"),
        Index("ix_viewer_states_recent", "viewer_name", "last_played_at"),
    )

    id: int | None = Field(default=None, primary_key=True)
    viewer_name: str = Field(index=True)
    entity_type: str  # "movie" | "series" | "episode"
    entity_id: int = Field(index=True)
    watched: bool = Field(default=False)
    watched_at: datetime | None = Field(default=None)
    personal_rating: int | None = Field(default=None)
    in_watchlist: bool = Field(default=False)
    position_seconds: int = Field(default=0)
    duration_seconds: int | None = Field(default=None)
    last_played_at: datetime | None = Field(default=None)
    updated_at: datetime = Field(default_factory=utcnow)
