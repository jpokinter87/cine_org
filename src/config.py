"""
Configuration de l'application via pydantic-settings.

La configuration est chargée depuis les variables d'environnement avec le préfixe CINEORG_,
et peut optionnellement être fournie via un fichier .env.

Les clés API (TMDB, TVDB) sont optionnelles - les fonctionnalités sont désactivées si non fournies.
"""

from pathlib import Path
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Trouver le fichier .env à la racine du projet (parent de src/)
_PROJECT_ROOT = Path(__file__).parent.parent
_ENV_FILE = _PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    """Paramètres de l'application avec support des variables d'environnement.

    Tous les paramètres peuvent être surchargés via des variables d'environnement
    avec le préfixe CINEORG_.
    Exemple : CINEORG_LOG_LEVEL=DEBUG

    Les chemins sont automatiquement étendus (~ -> répertoire home).
    """

    model_config = SettingsConfigDict(
        env_prefix="CINEORG_",
        env_file=_ENV_FILE if _ENV_FILE.exists() else ".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Chemins (avec expansion ~)
    downloads_dir: Path = Field(default=Path("~/Downloads"))
    storage_dir: Path = Field(default=Path("~/Videos/storage"))
    video_dir: Path = Field(default=Path("~/Videos/video"))
    jellyfin_dir: Path = Field(default=Path("/media/Serveur/JellyfinLib"))
    jellyfin_partage_dir: Path = Field(
        default=Path("/media/Serveur/JellyfinLib/Partage")
    )

    # Base de données (ancrée sur la racine du projet pour éviter les bases parasites selon le CWD)
    database_url: str = Field(default=f"sqlite:///{_PROJECT_ROOT / 'cineorg.db'}")
    # Cache SQLite dédié aux datasets IMDb (imdb_ratings + imdb_akas filtrée FR/EN)
    imdb_cache_path: Path = Field(default=_PROJECT_ROOT / "imdb_cache.db")

    # Clés API (OPTIONNELLES - fonctionnalités API désactivées si non définies)
    tmdb_api_key: Optional[str] = Field(default=None)
    tvdb_api_key: Optional[str] = Field(default=None)
    jellyfin_url: str = Field(default="http://localhost:8096")
    jellyfin_api_key: Optional[str] = Field(default=None)

    # Traitement
    min_file_size_mb: int = Field(default=100, ge=1)
    max_files_per_subdir: int = Field(default=50, ge=1)
    match_score_threshold: int = Field(default=85, ge=0, le=100)

    # Sandbox (isolation des fichiers orphelins pour revue)
    sandbox_dir: Optional[Path] = Field(default=None)

    # Hardlinks seeding (durée de rétention des hardlinks dans downloads/)
    hardlink_retention_days: int = Field(default=90, ge=1)

    # Deluge (retrait des torrents à l'expiration du seeding ; actif si identifiants)
    deluge_host: str = Field(default="127.0.0.1")
    deluge_port: int = Field(default=58846)
    deluge_username: Optional[str] = Field(default=None)
    deluge_password: Optional[str] = Field(default=None)

    @property
    def deluge_enabled(self) -> bool:
        """Vrai si les identifiants Deluge sont renseignés."""
        return bool(self.deluge_username and self.deluge_password)

    @property
    def resolved_sandbox_dir(self) -> Path:
        """Répertoire sandbox résolu : valeur explicite ou {storage_dir}/.sandbox."""
        if self.sandbox_dir is not None:
            return self.sandbox_dir
        return self.storage_dir / ".sandbox"

    # Profils spectateurs légers du foyer (séparés par des virgules ; 1er = défaut)
    viewer_profiles: str = Field(default="JP,Patricia,Willow")

    @property
    def viewer_profiles_list(self) -> list[str]:
        """Liste ordonnée et dédupliquée des profils spectateurs du foyer."""
        seen: set[str] = set()
        result: list[str] = []
        for raw in self.viewer_profiles.split(","):
            name = raw.strip()
            if name and name not in seen:
                seen.add(name)
                result.append(name)
        return result or ["JP"]

    @property
    def default_viewer_profile(self) -> str:
        """Premier profil de la liste (profil par défaut / rétrocompatible)."""
        return self.viewer_profiles_list[0]

    # Logging (fichier + stderr, rotation 10MB, 5 fichiers de rétention)
    log_level: str = Field(default="INFO")
    log_file: Path = Field(default=Path("logs/cineorg.log"))
    log_rotation_size: str = Field(default="10 MB")
    log_retention_count: int = Field(default=5)

    @field_validator(
        "downloads_dir",
        "storage_dir",
        "video_dir",
        "jellyfin_dir",
        "jellyfin_partage_dir",
        "sandbox_dir",
        "imdb_cache_path",
        "log_file",
        mode="before",
    )
    @classmethod
    def expand_path(cls, v: str | Path | None) -> Path | None:
        """Étend ~ vers le répertoire home dans les chemins."""
        if v is None:
            return None
        return Path(v).expanduser()

    @property
    def tmdb_enabled(self) -> bool:
        """Vérifie si l'API TMDB est configurée."""
        return bool(self.tmdb_api_key and self.tmdb_api_key.strip())

    @property
    def tvdb_enabled(self) -> bool:
        """Vérifie si l'API TVDB est configurée."""
        return bool(self.tvdb_api_key and self.tvdb_api_key.strip())

    @property
    def jellyfin_api_enabled(self) -> bool:
        """Vérifie si la clé API Jellyfin est configurée (partage SP3b)."""
        return bool(self.jellyfin_api_key and self.jellyfin_api_key.strip())
