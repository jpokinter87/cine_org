"""Tests Lot 2 (point 3.2) : migrations versionnées (PRAGMA user_version) et session_scope."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import event, text
from sqlmodel import create_engine

from src.infrastructure.persistence import database


def test_init_db_sets_user_version_and_skips_pragma_table_info_on_second_run(
    tmp_path: Path, monkeypatch
):
    db_path = tmp_path / "cineorg.db"
    monkeypatch.setenv("CINEORG_DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setattr(database, "_engine", None)

    database.init_db()
    engine = database.get_engine()

    with engine.connect() as conn:
        version = conn.execute(text("PRAGMA user_version")).scalar_one()
    assert version == database.SCHEMA_VERSION

    # 2e appel : aucun PRAGMA table_info ne doit être réexécuté
    pragma_table_info_calls: list[str] = []

    def _listener(conn, cursor, statement, parameters, context, executemany):
        if "table_info" in statement.lower():
            pragma_table_info_calls.append(statement)

    event.listen(engine, "before_cursor_execute", _listener)
    try:
        database._run_migrations()
    finally:
        event.remove(engine, "before_cursor_execute", _listener)

    assert pragma_table_info_calls == []


def test_legacy_db_with_user_version_zero_gets_migrated_and_stamped(
    tmp_path: Path, monkeypatch
):
    """Une base ancienne (user_version=0) sans colonnes récentes est migrée puis tamponnée."""
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE video_files (id INTEGER PRIMARY KEY, path VARCHAR)")
    conn.execute("CREATE TABLE movies (id INTEGER PRIMARY KEY, title VARCHAR)")
    conn.execute("CREATE TABLE series (id INTEGER PRIMARY KEY, title VARCHAR)")
    conn.execute(
        "CREATE TABLE episodes "
        "(id INTEGER PRIMARY KEY, series_id INTEGER, title VARCHAR, file_path VARCHAR)"
    )
    conn.execute(
        "CREATE TABLE movie_versions (id INTEGER PRIMARY KEY, movie_id INTEGER, file_path VARCHAR)"
    )
    conn.commit()
    conn.close()

    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    monkeypatch.setattr(database, "_engine", engine)

    database._run_migrations()

    with engine.connect() as c:
        assert (
            c.execute(text("PRAGMA user_version")).scalar_one()
            == database.SCHEMA_VERSION
        )
        movie_cols = {r[1] for r in c.execute(text("PRAGMA table_info(movies)")).all()}
        series_cols = {r[1] for r in c.execute(text("PRAGMA table_info(series)")).all()}
        ep_cols = {r[1] for r in c.execute(text("PRAGMA table_info(episodes)")).all()}
        assert {
            "vote_average",
            "imdb_rating",
            "watched",
            "collection_id",
            "poster_override",
        } <= movie_cols
        assert {"tmdb_id", "completeness_status", "has_missing_episodes"} <= series_cols
        assert {"is_extra", "episode_end"} <= ep_cols


def test_session_scope_closes_on_exception_and_respects_get_session_patch():
    fake_session = MagicMock()

    def _fake_gen():
        yield fake_session

    with patch.object(database, "get_session", side_effect=_fake_gen):
        with pytest.raises(RuntimeError, match="boom"):
            with database.session_scope() as s:
                assert s is fake_session
                raise RuntimeError("boom")

    fake_session.close.assert_called_once()
