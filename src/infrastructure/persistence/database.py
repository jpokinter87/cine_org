"""
Configuration de la base de donnees SQLite pour CineOrg.

Ce module fournit :
- Engine SQLite avec configuration optimisee pour multi-thread
- Session factory avec context manager
- Fonction d'initialisation des tables

La base de donnees est configuree via CINEORG_DATABASE_URL (defaut: sqlite:///cineorg.db).
"""

import json
import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from loguru import logger
from sqlalchemy import Engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool
from sqlmodel import Session, SQLModel, create_engine

# Version courante du schéma SQLite (stockée dans PRAGMA user_version).
# Incrémenter à chaque nouvelle migration dans _run_migrations().
SCHEMA_VERSION = 16

# Engine global - initialise lors du premier appel a get_engine()
_engine: Optional[Engine] = None
# Engine dédié au cache IMDb séparé (imdb_cache.db)
_imdb_engine: Optional[Engine] = None


def _attach_imdb_cache_if_present(cursor: sqlite3.Cursor) -> None:
    """Attache imdb_cache.db sur les connexions fichier si présent sur disque."""
    rows = cursor.execute("PRAGMA database_list").fetchall()
    attached_names = {row[1] for row in rows}
    if "imdb_cache" in attached_names:
        return
    main_file = next((row[2] for row in rows if row[1] == "main"), "")
    if not main_file:
        # Base :memory: ou temporaire : ne pas attacher un cache fichier
        return
    from src.config import Settings

    cache_path = Settings().imdb_cache_path
    if not cache_path.exists():
        return
    try:
        if Path(main_file).resolve() == cache_path.resolve():
            return
    except OSError:
        return
    cursor.execute("ATTACH DATABASE ? AS imdb_cache", (str(cache_path),))


@event.listens_for(Engine, "connect")
def _register_sqlite_udfs(dbapi_connection, connection_record) -> None:
    """
    Enregistre les UDF SQLite sur chaque connexion DBAPI.

    - ``unaccent(text)`` : supprime les diacritiques (é→e, œuvre→œuvre).
      Utilise ``src.utils.helpers.normalize_accents`` (NFD + filtre Mn).
      Permet une recherche SQL insensible aux accents (phase 43-01).

    ``deterministic=True`` autorise l'usage dans les index et le cache
    de requete (requiert Python 3.8+ et SQLite 3.8.3+ — OK en 2026).
    Fallback silencieux sans le flag si l'environnement est trop ancien.
    """
    if not isinstance(dbapi_connection, sqlite3.Connection):
        return

    from src.utils.helpers import normalize_accents

    def _safe_unaccent(text: Optional[str]) -> Optional[str]:
        if text is None:
            return None
        return normalize_accents(text)

    try:
        dbapi_connection.create_function(
            "unaccent", 1, _safe_unaccent, deterministic=True
        )
    except TypeError:
        # Ancienne version : signature sans deterministic
        dbapi_connection.create_function("unaccent", 1, _safe_unaccent)

    # Configuration SQLite robuste pour concurrence web/CLI et intégrité FK
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        _attach_imdb_cache_if_present(cursor)
    except sqlite3.OperationalError:
        # Ex. base ouverte en lecture seule
        pass
    finally:
        cursor.close()


def get_engine() -> Engine:
    """
    Retourne l'engine SQLite, en le creant si necessaire.

    Utilise la configuration de l'application pour le chemin de la BDD.
    """
    global _engine
    if _engine is None:
        from src.config import Settings

        settings = Settings()

        # Creer le repertoire parent si l'URL est un fichier SQLite
        db_url = settings.database_url
        if db_url.startswith("sqlite:///") and not db_url.startswith(
            "sqlite:///:memory:"
        ):
            db_path = Path(db_url.replace("sqlite:///", ""))
            db_path.parent.mkdir(exist_ok=True, parents=True)

        _engine = create_engine(
            db_url,
            echo=False,
            connect_args={"check_same_thread": False},
            poolclass=NullPool,
        )
    return _engine


def get_session() -> Generator[Session, None, None]:
    """
    Generateur de session SQLModel.

    Utilisation avec next() ou dans une boucle for :
        session = next(get_session())
        try:
            # operations
        finally:
            session.close()

    Ou avec context manager :
        with session_scope() as session:
            # operations

    Yields:
        Session SQLModel connectee a l'engine SQLite
    """
    with Session(get_engine()) as session:
        yield session


@contextmanager
def session_scope(session_factory=None) -> Generator[Session, None, None]:
    """Context manager garantissant la fermeture de la session SQLModel.

    Délègue à ``session_factory`` (ou ``get_session()`` par défaut) pour rester
    compatible avec les tests qui surchargent ``get_session``.
    """
    factory = session_factory if session_factory is not None else get_session
    gen = factory()
    session = next(gen)
    try:
        yield session
    finally:
        try:
            next(gen)
        except StopIteration:
            pass
        else:
            gen.close()
        session.close()


def get_imdb_engine(cache_path: Path | None = None) -> Engine:
    """Retourne l'engine SQLite dédié au cache IMDb (imdb_cache.db)."""
    global _imdb_engine
    if cache_path is not None:
        cache_path = Path(cache_path)
        cache_path.parent.mkdir(exist_ok=True, parents=True)
        return create_engine(
            f"sqlite:///{cache_path}",
            echo=False,
            connect_args={"check_same_thread": False},
            poolclass=NullPool,
        )
    if _imdb_engine is None:
        from src.config import Settings

        resolved = Settings().imdb_cache_path
        resolved.parent.mkdir(exist_ok=True, parents=True)
        _imdb_engine = create_engine(
            f"sqlite:///{resolved}",
            echo=False,
            connect_args={"check_same_thread": False},
            poolclass=NullPool,
        )
    return _imdb_engine


def init_imdb_db(cache_path: Path | None = None) -> Path:
    """Crée les tables et index du cache IMDb dédié (imdb_ratings + imdb_akas)."""
    from sqlalchemy import text

    from src.config import Settings

    target = Path(cache_path) if cache_path is not None else Settings().imdb_cache_path
    engine = get_imdb_engine(target)
    with engine.connect() as conn:
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS imdb_ratings ("
                "tconst VARCHAR NOT NULL PRIMARY KEY, "
                "average_rating FLOAT NOT NULL, "
                "num_votes INTEGER NOT NULL, "
                "last_updated DATE)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS imdb_akas ("
                "id INTEGER PRIMARY KEY, "
                "tconst VARCHAR NOT NULL, "
                "title VARCHAR NOT NULL, "
                "title_normalized VARCHAR NOT NULL, "
                "region VARCHAR, "
                "language VARCHAR)"
            )
        )
        conn.execute(
            text("CREATE INDEX IF NOT EXISTS ix_imdb_akas_tconst ON imdb_akas (tconst)")
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_imdb_akas_title_normalized "
                "ON imdb_akas (title_normalized)"
            )
        )
        conn.commit()
    return target


@contextmanager
def imdb_session_scope(
    cache_path: Path | None = None,
) -> Generator[Session, None, None]:
    """Context manager ouvrant une session sur la base de cache IMDb."""
    with Session(get_imdb_engine(cache_path)) as session:
        yield session


def init_db() -> None:
    """
    Initialise la base de donnees en creant toutes les tables.

    Cette fonction importe les modeles pour enregistrer leurs metadonnees
    dans SQLModel.metadata, puis cree les tables correspondantes si elles
    n'existent pas deja.

    Doit etre appelee une fois au demarrage de l'application.
    """
    # Import des modeles pour enregistrer leurs metadonnees
    # L'import est fait ici pour eviter les imports circulaires
    from src.config import Settings
    from src.infrastructure.persistence import models  # noqa: F401

    # Si imdb_cache.db existe déjà, ne pas recréer une table imdb_ratings vide
    # dans cineorg.db (elle masquerait la table attachée imdb_cache.imdb_ratings).
    tables = None
    if Settings().imdb_cache_path.exists():
        tables = [
            t for t in SQLModel.metadata.sorted_tables if t.name != "imdb_ratings"
        ]

    # Creation des tables
    SQLModel.metadata.create_all(get_engine(), tables=tables)

    # Migrations automatiques
    _run_migrations()


def _backfill_completeness_flags(conn) -> None:
    """Rétro-remplit has_missing_episodes/seasons depuis completeness_missing_json.

    Utilisé par la Migration 14 pour peupler les nouvelles colonnes sans exiger
    une re-vérification complète (appels TVDB) de toutes les séries.
    """
    from sqlalchemy import text

    rows = conn.execute(
        text(
            "SELECT id, completeness_missing_json FROM series "
            "WHERE completeness_missing_json IS NOT NULL"
        )
    ).fetchall()
    for row in rows:
        series_id, raw = row[0], row[1]
        try:
            detail = json.loads(raw)
        except (ValueError, TypeError):
            continue
        has_eps = 1 if detail.get("missing_episodes") else 0
        has_seasons = 1 if detail.get("missing_seasons") else 0
        conn.execute(
            text(
                "UPDATE series SET has_missing_episodes = :eps, "
                "has_missing_seasons = :seasons WHERE id = :id"
            ),
            {"eps": has_eps, "seasons": has_seasons, "id": series_id},
        )


def _backfill_episode_end(conn) -> None:
    """Rétro-remplit episode_end depuis les noms de fichiers existants.

    Utilisé par la Migration 15. Le pré-filtre SQL restreint l'analyse aux
    quelques chemins ressemblant à une plage d'épisodes ; le parsing réel (et
    le garde-fou sur l'écart) est délégué à _extract_episode_end.
    """
    from sqlalchemy import text

    from src.adapters.cli.helpers import _extract_episode_end

    rows = conn.execute(
        text(
            "SELECT id, file_path FROM episodes "
            "WHERE episode_end IS NULL AND file_path IS NOT NULL "
            "AND (file_path GLOB '*[Ee][0-9][0-9]-[Ee][0-9][0-9]*' "
            "  OR file_path GLOB '*[Ee][0-9][0-9]-[0-9][0-9]*')"
        )
    ).fetchall()
    for episode_id, file_path in rows:
        episode_end = _extract_episode_end(Path(file_path).name)
        if episode_end is None:
            continue
        conn.execute(
            text("UPDATE episodes SET episode_end = :end WHERE id = :id"),
            {"end": episode_end, "id": episode_id},
        )


def _run_migrations() -> None:
    """
    Execute les migrations de schema necessaires.

    Verifie et ajoute les colonnes manquantes dans les tables existantes.
    SQLModel.metadata.create_all() ne modifie pas les tables existantes,
    donc cette fonction est necessaire pour les mises a jour de schema.
    """
    from sqlalchemy import text

    engine = get_engine()

    with engine.connect() as conn:
        current_version = conn.execute(text("PRAGMA user_version")).scalar_one()
        if current_version >= SCHEMA_VERSION:
            return

        if current_version < 15:
            # Migrations historiques 1..15 (détection par PRAGMA table_info)
            _run_legacy_migrations_1_to_15(conn)

        if current_version < 16:
            # Migration 16: table viewer_states (profils spectateurs, watchlist, reprise)
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS viewer_states ("
                    "id INTEGER PRIMARY KEY, "
                    "viewer_name VARCHAR NOT NULL, "
                    "entity_type VARCHAR NOT NULL, "
                    "entity_id INTEGER NOT NULL, "
                    "watched BOOLEAN NOT NULL DEFAULT 0, "
                    "watched_at DATETIME, "
                    "personal_rating INTEGER, "
                    "in_watchlist BOOLEAN NOT NULL DEFAULT 0, "
                    "position_seconds INTEGER NOT NULL DEFAULT 0, "
                    "duration_seconds INTEGER, "
                    "last_played_at DATETIME, "
                    "updated_at DATETIME NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_viewer_states_key "
                    "ON viewer_states (viewer_name, entity_type, entity_id)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_viewer_states_watchlist "
                    "ON viewer_states (viewer_name, in_watchlist)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_viewer_states_recent "
                    "ON viewer_states (viewer_name, last_played_at)"
                )
            )
            conn.commit()

        conn.execute(text(f"PRAGMA user_version = {SCHEMA_VERSION}"))
        conn.commit()


def _run_legacy_migrations_1_to_15(conn) -> None:
    """Migrations historiques 1 à 15 (avant passage au suivi strict par user_version)."""
    from sqlalchemy import text

    if True:
        # Migration 1: Ajouter symlink_path a video_files si manquante
        result = conn.execute(text("PRAGMA table_info(video_files)"))
        columns = [row[1] for row in result.fetchall()]

        if "symlink_path" not in columns:
            conn.execute(
                text("ALTER TABLE video_files ADD COLUMN symlink_path VARCHAR")
            )
            conn.commit()

        # Migration 2: Ajouter vote_average et vote_count a movies si manquantes
        result = conn.execute(text("PRAGMA table_info(movies)"))
        movie_columns = [row[1] for row in result.fetchall()]

        if "vote_average" not in movie_columns:
            conn.execute(text("ALTER TABLE movies ADD COLUMN vote_average REAL"))
            conn.commit()

        if "vote_count" not in movie_columns:
            conn.execute(text("ALTER TABLE movies ADD COLUMN vote_count INTEGER"))
            conn.commit()

        # Migration 3: Ajouter vote_average et vote_count a series si manquantes
        result = conn.execute(text("PRAGMA table_info(series)"))
        series_columns = [row[1] for row in result.fetchall()]

        if "vote_average" not in series_columns:
            conn.execute(text("ALTER TABLE series ADD COLUMN vote_average REAL"))
            conn.commit()

        if "vote_count" not in series_columns:
            conn.execute(text("ALTER TABLE series ADD COLUMN vote_count INTEGER"))
            conn.commit()

        # Migration 4: Ajouter imdb_rating et imdb_votes a movies si manquantes
        result = conn.execute(text("PRAGMA table_info(movies)"))
        movie_columns = [row[1] for row in result.fetchall()]

        if "imdb_rating" not in movie_columns:
            conn.execute(text("ALTER TABLE movies ADD COLUMN imdb_rating REAL"))
            conn.commit()

        if "imdb_votes" not in movie_columns:
            conn.execute(text("ALTER TABLE movies ADD COLUMN imdb_votes INTEGER"))
            conn.commit()

        # Migration 5: Ajouter imdb_rating et imdb_votes a series si manquantes
        result = conn.execute(text("PRAGMA table_info(series)"))
        series_columns = [row[1] for row in result.fetchall()]

        if "imdb_rating" not in series_columns:
            conn.execute(text("ALTER TABLE series ADD COLUMN imdb_rating REAL"))
            conn.commit()

        if "imdb_votes" not in series_columns:
            conn.execute(text("ALTER TABLE series ADD COLUMN imdb_votes INTEGER"))
            conn.commit()

        # Migration 6: Ajouter tmdb_id a series si manquante
        result = conn.execute(text("PRAGMA table_info(series)"))
        series_columns = [row[1] for row in result.fetchall()]

        if "tmdb_id" not in series_columns:
            conn.execute(text("ALTER TABLE series ADD COLUMN tmdb_id INTEGER"))
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_series_tmdb_id ON series(tmdb_id)")
            )
            conn.commit()

        # Migration 7: Ajouter watched et personal_rating a movies si manquantes
        result = conn.execute(text("PRAGMA table_info(movies)"))
        movie_columns = [row[1] for row in result.fetchall()]

        if "watched" not in movie_columns:
            conn.execute(
                text("ALTER TABLE movies ADD COLUMN watched BOOLEAN DEFAULT 0")
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_movies_watched ON movies(watched)")
            )
            conn.commit()

        if "personal_rating" not in movie_columns:
            conn.execute(text("ALTER TABLE movies ADD COLUMN personal_rating INTEGER"))
            conn.commit()

        # Migration 8: Ajouter watched et personal_rating a series si manquantes
        result = conn.execute(text("PRAGMA table_info(series)"))
        series_columns = [row[1] for row in result.fetchall()]

        if "watched" not in series_columns:
            conn.execute(
                text("ALTER TABLE series ADD COLUMN watched BOOLEAN DEFAULT 0")
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_series_watched ON series(watched)")
            )
            conn.commit()

        if "personal_rating" not in series_columns:
            conn.execute(text("ALTER TABLE series ADD COLUMN personal_rating INTEGER"))
            conn.commit()

        # Migration 9: Ajouter collection_id et collection_name a movies si manquantes
        result = conn.execute(text("PRAGMA table_info(movies)"))
        movie_columns = [row[1] for row in result.fetchall()]

        if "collection_id" not in movie_columns:
            conn.execute(text("ALTER TABLE movies ADD COLUMN collection_id INTEGER"))
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_movies_collection_id ON movies(collection_id)"
                )
            )
            conn.commit()

        if "collection_name" not in movie_columns:
            conn.execute(text("ALTER TABLE movies ADD COLUMN collection_name VARCHAR"))
            conn.commit()

        # Migration 10: Ajouter is_extra a episodes si manquante
        # (Phase 42-01 : episodes hors canon des decoupages alternatifs)
        result = conn.execute(text("PRAGMA table_info(episodes)"))
        episode_columns = [row[1] for row in result.fetchall()]

        if "is_extra" not in episode_columns:
            conn.execute(
                text(
                    "ALTER TABLE episodes ADD COLUMN is_extra "
                    "BOOLEAN NOT NULL DEFAULT 0"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_episodes_is_extra "
                    "ON episodes(is_extra)"
                )
            )
            conn.commit()

        # Migration 11: Overrides manuels sur movies (phase 42-02)
        result = conn.execute(text("PRAGMA table_info(movies)"))
        movie_columns = [row[1] for row in result.fetchall()]

        if "poster_override" not in movie_columns:
            conn.execute(text("ALTER TABLE movies ADD COLUMN poster_override VARCHAR"))
            conn.commit()
        if "overview_override" not in movie_columns:
            conn.execute(
                text("ALTER TABLE movies ADD COLUMN overview_override VARCHAR")
            )
            conn.commit()
        if "cast_override_json" not in movie_columns:
            conn.execute(
                text("ALTER TABLE movies ADD COLUMN cast_override_json VARCHAR")
            )
            conn.commit()
        if "preserve_overrides" not in movie_columns:
            conn.execute(
                text(
                    "ALTER TABLE movies ADD COLUMN preserve_overrides "
                    "BOOLEAN NOT NULL DEFAULT 0"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_movies_preserve_overrides "
                    "ON movies(preserve_overrides)"
                )
            )
            conn.commit()

        # Migration 12: Overrides manuels sur series (phase 42-02)
        result = conn.execute(text("PRAGMA table_info(series)"))
        series_columns = [row[1] for row in result.fetchall()]

        if "poster_override" not in series_columns:
            conn.execute(text("ALTER TABLE series ADD COLUMN poster_override VARCHAR"))
            conn.commit()
        if "overview_override" not in series_columns:
            conn.execute(
                text("ALTER TABLE series ADD COLUMN overview_override VARCHAR")
            )
            conn.commit()
        if "cast_override_json" not in series_columns:
            conn.execute(
                text("ALTER TABLE series ADD COLUMN cast_override_json VARCHAR")
            )
            conn.commit()
        if "preserve_overrides" not in series_columns:
            conn.execute(
                text(
                    "ALTER TABLE series ADD COLUMN preserve_overrides "
                    "BOOLEAN NOT NULL DEFAULT 0"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_series_preserve_overrides "
                    "ON series(preserve_overrides)"
                )
            )
            conn.commit()

        # Unicité des versions d'un film : un même fichier ne compte qu'une fois
        try:
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS ux_movie_versions_file "
                    "ON movie_versions(movie_id, file_path)"
                )
            )
            conn.commit()
        except IntegrityError:
            conn.rollback()
            logger.warning("Versions de films en double : unicité non garantie")

        # Migration 13: Colonnes de complétude sur series (phase série-completeness)
        result = conn.execute(text("PRAGMA table_info(series)"))
        series_columns = [row[1] for row in result.fetchall()]

        if "completeness_status" not in series_columns:
            conn.execute(
                text("ALTER TABLE series ADD COLUMN completeness_status VARCHAR")
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_series_completeness_status "
                    "ON series(completeness_status)"
                )
            )
            conn.commit()
        if "completeness_checked_at" not in series_columns:
            conn.execute(
                text("ALTER TABLE series ADD COLUMN completeness_checked_at DATETIME")
            )
            conn.commit()
        if "completeness_missing_json" not in series_columns:
            conn.execute(
                text("ALTER TABLE series ADD COLUMN completeness_missing_json VARCHAR")
            )
            conn.commit()

        # Migration 14: granularité de complétude (épisodes vs saisons manquantes)
        result = conn.execute(text("PRAGMA table_info(series)"))
        series_columns = [row[1] for row in result.fetchall()]

        if "has_missing_episodes" not in series_columns:
            conn.execute(
                text(
                    "ALTER TABLE series ADD COLUMN has_missing_episodes "
                    "BOOLEAN NOT NULL DEFAULT 0"
                )
            )
            conn.execute(
                text(
                    "ALTER TABLE series ADD COLUMN has_missing_seasons "
                    "BOOLEAN NOT NULL DEFAULT 0"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_series_has_missing_episodes "
                    "ON series(has_missing_episodes)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_series_has_missing_seasons "
                    "ON series(has_missing_seasons)"
                )
            )
            _backfill_completeness_flags(conn)
            conn.commit()

        # Migration 15: episode_end sur episodes (fichiers multi-episodes)
        result = conn.execute(text("PRAGMA table_info(episodes)"))
        episode_columns = [row[1] for row in result.fetchall()]

        if "episode_end" not in episode_columns:
            conn.execute(text("ALTER TABLE episodes ADD COLUMN episode_end INTEGER"))
            _backfill_episode_end(conn)
            conn.commit()
