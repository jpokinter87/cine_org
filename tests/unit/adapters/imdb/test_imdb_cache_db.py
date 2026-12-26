"""Tests de la base dédiée imdb_cache.db, de l'ATTACH SQLite et de la migration."""

from __future__ import annotations

import gzip
import sqlite3
from pathlib import Path

from sqlalchemy import text
from sqlmodel import Session, SQLModel, create_engine, select

from src.adapters.imdb.dataset_importer import (
    IMDbDatasetImporter,
    migrate_imdb_cache,
)
from src.adapters.imdb.tsv_parser import TSVParser
from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import MovieModel, SeriesModel
from src.web.routes.library.helpers import (
    _akas_table_exists,
    _matched_french_aliases,
    _title_search_filter,
)


def _write_tsv(path: Path, header: str, rows: list[str], gz: bool = False) -> Path:
    content = "\n".join([header, *rows]) + "\n"
    if gz:
        with gzip.open(path, "wt", encoding="utf-8") as f:
            f.write(content)
    else:
        path.write_text(content, encoding="utf-8")
    return path


class TestParseAndImportAkas:
    def test_parse_akas_reads_tsv_and_gz(self, tmp_path: Path):
        parser = TSVParser()
        tsv = _write_tsv(
            tmp_path / "title.akas.tsv.gz",
            "titleId\tordering\ttitle\tregion\tlanguage\ttypes\tattributes\tisOriginalTitle",
            [
                "tt1740299\t1\tLe Maître du Haut Château\tFR\t\\N\timdbDisplay\t\\N\t0",
                "tt1740299\t2\tDer Mann im Hohen Schloss\tDE\tde\t\\N\t\\N\t0",
                "tt1740299\t3\tThe Man in the High Castle\tXWW\ten\t\\N\t\\N\t0",
            ],
            gz=True,
        )
        items = list(parser.parse_akas(tsv))
        assert len(items) == 3
        assert items[0] == {
            "tconst": "tt1740299",
            "title": "Le Maître du Haut Château",
            "region": "FR",
            "language": None,
        }
        assert items[2]["language"] == "en"

    def test_import_akas_filters_regions_and_languages(self, tmp_path: Path):
        cache_db = tmp_path / "imdb_cache.db"
        database.init_imdb_db(cache_db)

        tsv = _write_tsv(
            tmp_path / "title.akas.tsv",
            "titleId\tordering\ttitle\tregion\tlanguage\ttypes\tattributes\tisOriginalTitle",
            [
                "tt1740299\t1\tLe Maître du Haut Château\tFR\t\\N\timdbDisplay\t\\N\t0",
                "tt1740299\t2\tEl hombre en el castillo\tES\tes\t\\N\t\\N\t0",
                "tt1740299\t3\tThe Man in the High Castle\tUS\t\\N\t\\N\t\\N\t0",
                "tt1740299\t4\tHigh Castle International\tXWW\ten\t\\N\t\\N\t0",
                "tt1740299\t5\tDer Mann im Hohen Schloss\tDE\tde\t\\N\t\\N\t0",
                "tt1740299\t6\tQuébec Titre\tCA\tfr\t\\N\t\\N\t0",
            ],
        )

        with database.imdb_session_scope(cache_db) as session:
            importer = IMDbDatasetImporter(cache_dir=tmp_path, session=session)
            stats = importer.import_akas(tsv)
            assert stats.total == 6
            assert stats.imported == 4
            assert stats.skipped == 2

            rows = session.exec(
                text(
                    "SELECT tconst, title, title_normalized, region, language "
                    "FROM imdb_akas ORDER BY id"
                )
            ).all()
            assert len(rows) == 4
            assert rows[0][1] == "Le Maître du Haut Château"
            assert rows[0][2] == "le maitre du haut chateau"
            regions_langs = {(r[3], r[4]) for r in rows}
            assert ("ES", "es") not in regions_langs
            assert ("DE", "de") not in regions_langs

    def test_import_ratings_batch_upsert_and_stats(self, tmp_path: Path):
        cache_db = tmp_path / "imdb_cache.db"
        database.init_imdb_db(cache_db)

        tsv1 = _write_tsv(
            tmp_path / "ratings1.tsv",
            "tconst\taverageRating\tnumVotes",
            ["tt0111161\t9.2\t2800000", "tt0068646\t9.1\t1900000"],
        )
        tsv2 = _write_tsv(
            tmp_path / "ratings2.tsv",
            "tconst\taverageRating\tnumVotes",
            ["tt0111161\t9.3\t2900000"],
        )

        with database.imdb_session_scope(cache_db) as session:
            importer = IMDbDatasetImporter(cache_dir=tmp_path, session=session)
            s1 = importer.import_ratings(tsv1)
            assert s1.imported == 2
            s2 = importer.import_ratings(tsv2)
            assert s2.imported == 1

            assert importer.get_rating("tt0111161") == (9.3, 2900000)
            assert importer.get_rating("tt0068646") == (9.1, 1900000)
            stats = importer.get_stats()
            assert stats["count"] == 2
            assert stats["ratings_count"] == 2
            assert stats["akas_count"] == 0
            assert stats["last_updated"] is not None


class TestAttachImdbCache:
    def test_search_uses_attached_imdb_cache_db(self, tmp_path: Path, monkeypatch):
        main_db = tmp_path / "cineorg.db"
        cache_db = tmp_path / "imdb_cache.db"

        # Peupler imdb_cache.db uniquement (pas d'imdb_akas dans cineorg.db)
        database.init_imdb_db(cache_db)
        with database.imdb_session_scope(cache_db) as cache_session:
            tsv = _write_tsv(
                tmp_path / "title.akas.tsv",
                "titleId\tordering\ttitle\tregion\tlanguage\ttypes\tattributes\tisOriginalTitle",
                [
                    "tt1740299\t1\tLe Maître du Haut Château\tFR\t\\N\t\\N\t\\N\t0",
                    "tt1740299\t2\tThe Man in the High Castle\tUS\t\\N\t\\N\t\\N\t0",
                ],
            )
            IMDbDatasetImporter(cache_dir=tmp_path, session=cache_session).import_akas(
                tsv
            )

        monkeypatch.setenv("CINEORG_DATABASE_URL", f"sqlite:///{main_db}")
        monkeypatch.setenv("CINEORG_IMDB_CACHE_PATH", str(cache_db))
        monkeypatch.setattr(database, "_engine", None)
        monkeypatch.setattr(database, "_imdb_engine", None)

        engine = database.get_engine()
        SQLModel.metadata.create_all(engine)

        # Supprimer imdb_ratings de main pour vérifier l'isolation réelle
        with engine.connect() as conn:
            conn.execute(text("DROP TABLE IF EXISTS imdb_ratings"))
            conn.commit()

        with Session(engine) as session:
            # Confirmer que imdb_akas n'est PAS dans main
            in_main = session.exec(
                text(
                    "SELECT 1 FROM main.sqlite_master "
                    "WHERE type='table' AND name='imdb_akas'"
                )
            ).first()
            assert in_main is None

            # Mais _akas_table_exists la détecte via imdb_cache attachée
            assert _akas_table_exists(session) is True

            session.add(
                SeriesModel(
                    title="The Man in the High Castle",
                    original_title="The Man in the High Castle",
                    year=2015,
                    imdb_id="tt1740299",
                )
            )
            session.commit()

            filt = _title_search_filter(
                SeriesModel, "Le Maître du Haut-Château", include_akas=True
            )
            found = [
                s.title for s in session.exec(select(SeriesModel).where(filt)).all()
            ]
            assert found == ["The Man in the High Castle"]

            aliases = _matched_french_aliases(session, ["tt1740299"], "haut chateau")
            assert aliases == {"tt1740299": "Le Maître du Haut Château"}


class TestMigrateImdbCache:
    def _build_legacy_main_db(self, db_path: Path) -> None:
        engine = create_engine(f"sqlite:///{db_path}")
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            session.add(MovieModel(title="Le Parrain", year=1972, imdb_id="tt0068646"))
            session.commit()

        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE imdb_akas ("
            "id INTEGER PRIMARY KEY, tconst VARCHAR NOT NULL, "
            "title VARCHAR NOT NULL, title_normalized VARCHAR NOT NULL, "
            "region VARCHAR, language VARCHAR)"
        )
        conn.executemany(
            "INSERT INTO imdb_ratings (tconst, average_rating, num_votes, last_updated) "
            "VALUES (?, ?, ?, ?)",
            [
                ("tt0068646", 9.2, 2000000, "2026-12-01"),
                ("tt0111161", 9.3, 2900000, "2026-12-01"),
            ],
        )
        conn.executemany(
            "INSERT INTO imdb_akas (id, tconst, title, title_normalized, region, language) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (1, "tt0068646", "Le Parrain", "le parrain", "FR", None),
                (2, "tt0068646", "The Godfather", "the godfather", "US", None),
                (3, "tt0068646", "Der Pate", "der pate", "DE", "de"),
                (4, "tt0068646", "El Padrino", "el padrino", "ES", "es"),
                (5, "tt0068646", "Godfather Intl", "godfather intl", "XWW", "en"),
            ],
        )
        conn.commit()
        conn.close()

    def test_migrate_dry_run_touches_nothing(self, tmp_path: Path):
        main_db = tmp_path / "cineorg.db"
        cache_db = tmp_path / "imdb_cache.db"
        self._build_legacy_main_db(main_db)

        report = migrate_imdb_cache(main_db, cache_db, dry_run=True)
        assert report.ratings_migrated == 2
        assert report.akas_migrated == 3
        assert report.akas_total_source == 5
        assert not cache_db.exists()

    def test_migrate_moves_filtered_tables_and_vacuums_main(self, tmp_path: Path):
        main_db = tmp_path / "cineorg.db"
        cache_db = tmp_path / "imdb_cache.db"
        self._build_legacy_main_db(main_db)

        report = migrate_imdb_cache(main_db, cache_db, dry_run=False, keep_source=False)
        assert report.ratings_migrated == 2
        assert report.akas_migrated == 3
        assert report.dropped_from_main is True
        assert cache_db.exists()

        # Vérifier le contenu de imdb_cache.db
        c_conn = sqlite3.connect(cache_db)
        assert c_conn.execute("SELECT COUNT(*) FROM imdb_ratings").fetchone()[0] == 2
        assert c_conn.execute("SELECT COUNT(*) FROM imdb_akas").fetchone()[0] == 3
        indexes = {
            row[0]
            for row in c_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert "ix_imdb_akas_tconst" in indexes
        assert "ix_imdb_akas_title_normalized" in indexes
        c_conn.close()

        # Vérifier cineorg.db : movies intact, imdb_akas et imdb_ratings supprimées
        m_conn = sqlite3.connect(main_db)
        assert m_conn.execute("SELECT COUNT(*) FROM movies").fetchone()[0] == 1
        tables = {
            row[0]
            for row in m_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "imdb_akas" not in tables
        assert "imdb_ratings" not in tables
        m_conn.close()

    def test_migrate_keep_source_preserves_main_tables(self, tmp_path: Path):
        main_db = tmp_path / "cineorg.db"
        cache_db = tmp_path / "imdb_cache.db"
        self._build_legacy_main_db(main_db)

        report = migrate_imdb_cache(main_db, cache_db, dry_run=False, keep_source=True)
        assert report.dropped_from_main is False
        assert cache_db.exists()

        m_conn = sqlite3.connect(main_db)
        tables = {
            row[0]
            for row in m_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "imdb_akas" in tables
        assert "imdb_ratings" in tables
        m_conn.close()
