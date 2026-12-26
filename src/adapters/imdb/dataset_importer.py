"""
Gestionnaire d'import des datasets IMDb.

Telecharge et importe les datasets IMDb publics dans le cache SQLite dédié
(``imdb_cache.db``). Les datasets sont caches localement pour eviter les
telechargements repetitifs.

Datasets supportes:
- title.ratings.tsv.gz: Notes et nombre de votes
- title.akas.tsv.gz: Titres alternatifs (filtrés FR/US/GB ou langues fr/en)

Documentation: https://www.imdb.com/interfaces/
"""

import os
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Optional

import httpx
from sqlalchemy import text
from sqlmodel import Session, select

from src.adapters.imdb.tsv_parser import TSVParser
from src.infrastructure.persistence.models import IMDbRatingModel
from src.utils.helpers import normalize_accents


# URL de base des datasets IMDb
IMDB_DATASETS_BASE_URL = "https://datasets.imdbws.com"

# Régions et langues retenues pour imdb_akas (aligné avec library/helpers.py)
AKAS_ALLOWED_REGIONS = frozenset({"FR", "US", "GB"})
AKAS_ALLOWED_LANGUAGES = frozenset({"fr", "en"})


@dataclass
class IMDbDatasetStats:
    """Statistiques d'import des datasets IMDb."""

    total: int = 0
    imported: int = 0
    skipped: int = 0
    errors: int = 0


@dataclass
class IMDbMigrationReport:
    """Compte rendu de la migration des tables IMDb vers imdb_cache.db."""

    ratings_migrated: int = 0
    akas_total_source: int = 0
    akas_migrated: int = 0
    dropped_from_main: bool = False
    main_size_before: int = 0
    main_size_after: int = 0
    cache_size: int = 0


class IMDbDatasetImporter:
    """
    Gestionnaire d'import des datasets IMDb.

    Telecharge, cache et importe les datasets IMDb dans la base locale.
    """

    def __init__(
        self,
        cache_dir: Path,
        session: Session,
    ) -> None:
        """
        Initialise le gestionnaire d'import.

        Args:
            cache_dir: Repertoire pour le cache des fichiers telecharges
            session: Session SQLModel pour les operations DB
        """
        self._cache_dir = Path(cache_dir)
        self._session = session
        self._parser = TSVParser()

        # Creer le repertoire de cache si necessaire
        self._cache_dir.mkdir(parents=True, exist_ok=True)

    def needs_update(self, file_path: Path, max_age_days: int = 7) -> bool:
        """
        Verifie si un fichier de dataset doit etre mis a jour.

        Args:
            file_path: Chemin vers le fichier
            max_age_days: Age maximum en jours avant mise a jour

        Returns:
            True si le fichier n'existe pas ou est trop vieux
        """
        if not file_path.exists():
            return True

        # Verifier l'age du fichier
        mtime = file_path.stat().st_mtime
        file_date = date.fromtimestamp(mtime)
        age = (date.today() - file_date).days

        return age >= max_age_days

    async def download_dataset(self, name: str) -> Path:
        """
        Telecharge un dataset IMDb.

        Args:
            name: Nom du dataset (ex: "title.ratings")

        Returns:
            Chemin vers le fichier telecharge

        Raises:
            httpx.HTTPStatusError: Si le telechargement echoue
        """
        url = f"{IMDB_DATASETS_BASE_URL}/{name}.tsv.gz"
        file_path = self._cache_dir / f"{name}.tsv.gz"

        async with httpx.AsyncClient() as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()

                # Telecharger en streaming pour gerer les gros fichiers
                with open(file_path, "wb") as f:
                    async for chunk in response.aiter_bytes():
                        f.write(chunk)

        return file_path

    def import_ratings(self, file_path: Path) -> IMDbDatasetStats:
        """
        Importe les notes IMDb depuis un fichier title.ratings.tsv.gz.

        Les enregistrements existants sont mis a jour en batch via
        ``INSERT OR REPLACE``.
        """
        stats = IMDbDatasetStats()
        today_iso = date.today().isoformat()
        batch_size = 5000
        batch: list[dict] = []

        for record in self._parser.parse_ratings(file_path):
            stats.total += 1
            batch.append(
                {
                    "tconst": record["tconst"],
                    "average_rating": record["average_rating"],
                    "num_votes": record["num_votes"],
                    "last_updated": today_iso,
                }
            )
            if len(batch) >= batch_size:
                self._insert_batch(batch)
                stats.imported += len(batch)
                batch = []

        if batch:
            self._insert_batch(batch)
            stats.imported += len(batch)

        self._session.commit()
        return stats

    def _insert_batch(self, batch: list[dict]) -> None:
        """Insere un batch de notes IMDb avec INSERT OR REPLACE."""
        self._session.execute(
            text(
                "INSERT OR REPLACE INTO imdb_ratings "
                "(tconst, average_rating, num_votes, last_updated) "
                "VALUES (:tconst, :average_rating, :num_votes, :last_updated)"
            ),
            batch,
        )

    def import_akas(self, file_path: Path) -> IMDbDatasetStats:
        """
        Importe les titres alternatifs IMDb filtrés (FR/US/GB ou langues fr/en).

        Remplace intégralement le contenu de ``imdb_akas`` dans la session active.
        """
        stats = IMDbDatasetStats()
        self._session.execute(text("DELETE FROM imdb_akas"))

        batch_size = 5000
        batch: list[dict] = []

        for record in self._parser.parse_akas(file_path):
            stats.total += 1
            region = record["region"]
            language = record["language"]
            region_ok = bool(region and region.upper() in AKAS_ALLOWED_REGIONS)
            lang_ok = bool(language and language.lower() in AKAS_ALLOWED_LANGUAGES)
            if not (region_ok or lang_ok):
                stats.skipped += 1
                continue

            title = record["title"]
            normalized = normalize_accents(title).lower().strip()
            batch.append(
                {
                    "tconst": record["tconst"],
                    "title": title,
                    "title_normalized": normalized,
                    "region": region,
                    "language": language,
                }
            )
            if len(batch) >= batch_size:
                self._insert_akas_batch(batch)
                stats.imported += len(batch)
                batch = []

        if batch:
            self._insert_akas_batch(batch)
            stats.imported += len(batch)

        self._session.commit()
        return stats

    def _insert_akas_batch(self, batch: list[dict]) -> None:
        """Insère un batch de titres alternatifs dans imdb_akas."""
        self._session.execute(
            text(
                "INSERT INTO imdb_akas "
                "(tconst, title, title_normalized, region, language) "
                "VALUES (:tconst, :title, :title_normalized, :region, :language)"
            ),
            batch,
        )

    def get_rating(self, imdb_id: str) -> Optional[tuple[float, int]]:
        """
        Recupere les notes IMDb pour un ID donne.

        Args:
            imdb_id: ID IMDb (ex: "tt0499549")

        Returns:
            Tuple (average_rating, num_votes), ou None si non trouve
        """
        statement = select(
            IMDbRatingModel.average_rating,
            IMDbRatingModel.num_votes,
        ).where(IMDbRatingModel.tconst == imdb_id)

        result = self._session.exec(statement).first()

        return result if result else None

    def get_stats(self) -> dict:
        """
        Retourne les statistiques du cache IMDb local.

        Returns:
            Dictionnaire avec count (ratings), ratings_count, akas_count et last_updated
        """
        from sqlalchemy import func

        count_stmt = select(func.count()).select_from(IMDbRatingModel)
        count = self._session.exec(count_stmt).one()

        date_stmt = select(func.max(IMDbRatingModel.last_updated))
        last_updated = self._session.exec(date_stmt).first()

        akas_count = 0
        try:
            akas_row = self._session.exec(
                text("SELECT COUNT(*) FROM imdb_akas")
            ).first()
            akas_count = int(akas_row[0]) if akas_row else 0
        except Exception:
            akas_count = 0

        return {
            "count": count,
            "ratings_count": count,
            "akas_count": akas_count,
            "last_updated": last_updated,
        }


def migrate_imdb_cache(
    main_db_path: Path,
    cache_db_path: Path,
    *,
    dry_run: bool = False,
    keep_source: bool = False,
) -> IMDbMigrationReport:
    """Migre ``imdb_ratings`` et ``imdb_akas`` (filtrée FR/EN) vers ``imdb_cache.db``.

    Écrit d'abord dans un fichier temporaire, vérifie les comptages, remplace
    atomiquement ``cache_db_path``, puis (sauf ``keep_source=True``) supprime les
    deux tables de ``main_db_path`` et exécute ``VACUUM``.
    """
    main_db_path = Path(main_db_path)
    cache_db_path = Path(cache_db_path)
    report = IMDbMigrationReport(
        main_size_before=main_db_path.stat().st_size if main_db_path.exists() else 0
    )

    aka_filter = (
        "UPPER(COALESCE(region, '')) IN ('FR', 'US', 'GB') "
        "OR LOWER(COALESCE(language, '')) IN ('fr', 'en')"
    )

    src_conn = sqlite3.connect(f"file:{main_db_path}?mode=ro", uri=True)
    try:
        tables = {
            row[0]
            for row in src_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        has_ratings = "imdb_ratings" in tables
        has_akas = "imdb_akas" in tables

        if has_ratings:
            report.ratings_migrated = src_conn.execute(
                "SELECT COUNT(*) FROM imdb_ratings"
            ).fetchone()[0]
        if has_akas:
            report.akas_total_source = src_conn.execute(
                "SELECT COUNT(*) FROM imdb_akas"
            ).fetchone()[0]
            report.akas_migrated = src_conn.execute(
                f"SELECT COUNT(*) FROM imdb_akas WHERE {aka_filter}"
            ).fetchone()[0]
    finally:
        src_conn.close()

    if dry_run or (not has_ratings and not has_akas):
        report.main_size_after = report.main_size_before
        return report

    cache_db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cache_db_path.with_suffix(".db.tmp")
    tmp_path.unlink(missing_ok=True)

    dst_conn = sqlite3.connect(tmp_path)
    try:
        dst_conn.execute("PRAGMA journal_mode=OFF")
        dst_conn.execute("PRAGMA synchronous=OFF")
        dst_conn.execute(
            "CREATE TABLE imdb_ratings ("
            "tconst VARCHAR NOT NULL PRIMARY KEY, "
            "average_rating FLOAT NOT NULL, "
            "num_votes INTEGER NOT NULL, "
            "last_updated DATE)"
        )
        dst_conn.execute(
            "CREATE TABLE imdb_akas ("
            "id INTEGER PRIMARY KEY, "
            "tconst VARCHAR NOT NULL, "
            "title VARCHAR NOT NULL, "
            "title_normalized VARCHAR NOT NULL, "
            "region VARCHAR, "
            "language VARCHAR)"
        )
        dst_conn.execute("ATTACH DATABASE ? AS src_main", (str(main_db_path),))

        if has_ratings:
            dst_conn.execute(
                "INSERT OR REPLACE INTO imdb_ratings "
                "(tconst, average_rating, num_votes, last_updated) "
                "SELECT tconst, average_rating, num_votes, last_updated "
                "FROM src_main.imdb_ratings"
            )
        if has_akas:
            dst_conn.execute(
                "INSERT INTO imdb_akas "
                "(tconst, title, title_normalized, region, language) "
                "SELECT tconst, title, title_normalized, region, language "
                f"FROM src_main.imdb_akas WHERE {aka_filter}"
            )

        dst_conn.execute("CREATE INDEX ix_imdb_akas_tconst ON imdb_akas (tconst)")
        dst_conn.execute(
            "CREATE INDEX ix_imdb_akas_title_normalized ON imdb_akas (title_normalized)"
        )
        dst_conn.commit()
        dst_conn.execute("DETACH DATABASE src_main")

        # Vérification des comptages avant bascule
        copied_ratings = dst_conn.execute(
            "SELECT COUNT(*) FROM imdb_ratings"
        ).fetchone()[0]
        copied_akas = dst_conn.execute("SELECT COUNT(*) FROM imdb_akas").fetchone()[0]
        if (
            copied_ratings != report.ratings_migrated
            or copied_akas != report.akas_migrated
        ):
            raise RuntimeError(
                f"Écart de comptage lors de la migration IMDb : "
                f"ratings {copied_ratings}/{report.ratings_migrated}, "
                f"akas {copied_akas}/{report.akas_migrated}"
            )
        dst_conn.execute("PRAGMA journal_mode=WAL")
        dst_conn.commit()
    except Exception:
        dst_conn.close()
        tmp_path.unlink(missing_ok=True)
        raise
    else:
        dst_conn.close()

    os.replace(tmp_path, cache_db_path)
    report.cache_size = cache_db_path.stat().st_size

    if not keep_source:
        main_conn = sqlite3.connect(main_db_path)
        try:
            main_conn.execute("PRAGMA busy_timeout=30000")
            main_conn.execute("DROP TABLE IF EXISTS imdb_akas")
            main_conn.execute("DROP TABLE IF EXISTS imdb_ratings")
            main_conn.commit()
            main_conn.execute("VACUUM")
            report.dropped_from_main = True
        finally:
            main_conn.close()

    report.main_size_after = main_db_path.stat().st_size
    return report
