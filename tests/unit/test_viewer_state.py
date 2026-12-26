"""Tests unitaires Lot 3 (Étape 1) : profils spectateurs, ViewerStateModel et service viewer_state."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlmodel import Session, SQLModel, create_engine

from src.config import Settings
from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import (
    EpisodeModel,
    MovieModel,
    SeriesModel,
    ViewerStateModel,
)
from src.services import viewer_state
from src.utils.helpers import utcnow
from src.web.viewer import VIEWER_COOKIE_NAME, get_current_viewer


@pytest.fixture
def mem_session():
    """Session SQLite en mémoire avec toutes les tables créées."""
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def test_settings_viewer_profiles_defaults_and_parsing(monkeypatch):
    monkeypatch.delenv("CINEORG_VIEWER_PROFILES", raising=False)
    s = Settings()
    assert s.viewer_profiles_list == ["JP", "Patricia", "Willow"]
    assert s.default_viewer_profile == "JP"

    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", " Alice , Bob , , Alice ")
    s2 = Settings()
    assert s2.viewer_profiles_list == ["Alice", "Bob"]
    assert s2.default_viewer_profile == "Alice"

    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "   ")
    s3 = Settings()
    assert s3.viewer_profiles_list == ["JP"]
    assert s3.default_viewer_profile == "JP"


def test_get_current_viewer_cookie_validation(monkeypatch):
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia,Willow")
    assert get_current_viewer(None) == "JP"

    req_valid = SimpleNamespace(cookies={VIEWER_COOKIE_NAME: "Patricia"})
    assert get_current_viewer(req_valid) == "Patricia"

    req_unknown = SimpleNamespace(cookies={VIEWER_COOKIE_NAME: "Inconnu"})
    assert get_current_viewer(req_unknown) == "JP"

    req_empty = SimpleNamespace(cookies={})
    assert get_current_viewer(req_empty) == "JP"


def test_profiles_are_isolated_for_watched_rating_watchlist_and_position(
    mem_session: Session, monkeypatch
):
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia,Willow")
    movie = MovieModel(title="Inception", year=2010, file_path="/video/inception.mkv")
    mem_session.add(movie)
    mem_session.commit()
    mem_session.refresh(movie)

    # JP marque le film vu, le note 5 et sauvegarde une position
    st_jp = viewer_state.toggle_watched(mem_session, "JP", "movie", movie.id)
    assert st_jp.watched is True
    st_jp = viewer_state.set_rating(mem_session, "JP", "movie", movie.id, 5)
    assert st_jp.personal_rating == 5
    st_jp = viewer_state.toggle_watchlist(mem_session, "JP", "movie", movie.id)
    assert st_jp.in_watchlist is True

    # Patricia doit voir un état vierge
    st_pat = viewer_state.get_state(mem_session, "Patricia", "movie", movie.id)
    assert st_pat.watched is False
    assert st_pat.personal_rating is None
    assert st_pat.in_watchlist is False
    assert st_pat.position_seconds == 0

    # Patricia met le film en liste « À voir » et démarre une lecture
    viewer_state.toggle_watchlist(mem_session, "Patricia", "movie", movie.id)
    viewer_state.save_playback_position(
        mem_session,
        "Patricia",
        "movie",
        movie.id,
        position_seconds=1200,
        duration_seconds=7200,
    )

    # Vérification de l'isolation complète
    st_jp_after = viewer_state.get_state(mem_session, "JP", "movie", movie.id)
    st_pat_after = viewer_state.get_state(mem_session, "Patricia", "movie", movie.id)
    assert st_jp_after.watched is True
    assert st_jp_after.personal_rating == 5
    assert st_jp_after.position_seconds == 0
    assert st_pat_after.watched is False
    assert st_pat_after.personal_rating is None
    assert st_pat_after.in_watchlist is True
    assert st_pat_after.position_seconds == 1200


def test_default_viewer_mirrors_legacy_movie_and_series_fields(
    mem_session: Session, monkeypatch
):
    """Rétrocompatibilité : le profil par défaut lit et met à jour MovieModel/SeriesModel."""
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia,Willow")
    movie = MovieModel(
        title="Matrix",
        year=1999,
        watched=True,
        personal_rating=4,
    )
    series = SeriesModel(title="Severance", year=2022, watched=False)
    mem_session.add_all([movie, series])
    mem_session.commit()
    mem_session.refresh(movie)
    mem_session.refresh(series)

    # Lecture initiale avant toute ligne dans viewer_states : hérite de MovieModel pour JP
    st_jp = viewer_state.get_state(mem_session, "JP", "movie", movie.id)
    assert st_jp.watched is True
    assert st_jp.personal_rating == 4

    # Mais Patricia n'hérite PAS du flag historique de JP
    st_pat = viewer_state.get_state(mem_session, "Patricia", "movie", movie.id)
    assert st_pat.watched is False
    assert st_pat.personal_rating is None

    # Quand JP bascule watched / rating, MovieModel est maintenu en miroir
    viewer_state.toggle_watched(mem_session, "JP", "movie", movie.id)
    mem_session.refresh(movie)
    assert movie.watched is False

    # Cliquer la même note (4) l'efface (toggle off)
    viewer_state.set_rating(mem_session, "JP", "movie", movie.id, 4)
    mem_session.refresh(movie)
    assert movie.personal_rating is None

    # Patricia qui modifie sa propre note ou son vu ne touche pas MovieModel
    viewer_state.toggle_watched(mem_session, "Patricia", "movie", movie.id)
    viewer_state.set_rating(mem_session, "Patricia", "movie", movie.id, 3)
    mem_session.refresh(movie)
    assert movie.watched is False
    assert movie.personal_rating is None

    # Idem pour SeriesModel
    viewer_state.toggle_watched(mem_session, "JP", "series", series.id)
    mem_session.refresh(series)
    assert series.watched is True


def test_playback_position_thresholds_and_auto_watched(
    mem_session: Session, monkeypatch
):
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia")
    movie = MovieModel(title="Dune", year=2021, duration_seconds=9000)
    mem_session.add(movie)
    mem_session.commit()
    mem_session.refresh(movie)

    # < 30s : ignoré (position = 0)
    st = viewer_state.save_playback_position(
        mem_session, "JP", "movie", movie.id, position_seconds=18, duration_seconds=9000
    )
    assert st.position_seconds == 0
    assert st.watched is False

    # 30s .. 89% : sauvegardé
    st = viewer_state.save_playback_position(
        mem_session,
        "JP",
        "movie",
        movie.id,
        position_seconds=2540,
        duration_seconds=9000,
    )
    assert st.position_seconds == 2540
    assert st.duration_seconds == 9000
    assert st.last_played_at is not None
    assert st.watched is False

    # >= 90% : auto-marqué Vu + position remise à 0 (et miroir sur MovieModel pour JP)
    st = viewer_state.save_playback_position(
        mem_session,
        "JP",
        "movie",
        movie.id,
        position_seconds=8200,
        duration_seconds=9000,
    )
    assert st.watched is True
    assert st.watched_at is not None
    assert st.position_seconds == 0
    mem_session.refresh(movie)
    assert movie.watched is True

    # clear_playback_position remet la position à 0 sans toucher au statut watched
    viewer_state.save_playback_position(
        mem_session,
        "Patricia",
        "movie",
        movie.id,
        position_seconds=1500,
        duration_seconds=9000,
    )
    cleared = viewer_state.clear_playback_position(
        mem_session, "Patricia", "movie", movie.id
    )
    assert cleared.position_seconds == 0


def test_series_episode_tracking_season_toggle_and_progress(
    mem_session: Session, monkeypatch
):
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia")
    series = SeriesModel(title="Dark", year=2017)
    mem_session.add(series)
    mem_session.commit()
    mem_session.refresh(series)

    ep1 = EpisodeModel(
        series_id=series.id,
        season_number=1,
        episode_number=1,
        title="Secrets",
        file_path="/video/dark_s01e01.mkv",
    )
    ep2 = EpisodeModel(
        series_id=series.id,
        season_number=1,
        episode_number=2,
        title="Lies",
        file_path="/video/dark_s01e02.mkv",
    )
    ep3 = EpisodeModel(
        series_id=series.id,
        season_number=2,
        episode_number=1,
        title="Beginnings",
        file_path="/video/dark_s02e01.mkv",
    )
    ep_extra = EpisodeModel(
        series_id=series.id,
        season_number=0,
        episode_number=1,
        title="Bonus",
        file_path="/video/dark_s00e01.mkv",
        is_extra=True,
    )
    mem_session.add_all([ep1, ep2, ep3, ep_extra])
    mem_session.commit()
    for ep in (ep1, ep2, ep3, ep_extra):
        mem_session.refresh(ep)

    episodes = [ep1, ep2, ep3, ep_extra]

    # Au départ : 0/3 épisodes principaux vus, prochain épisode = S01E01
    prog0 = viewer_state.get_series_progress(mem_session, "JP", series.id, episodes)
    assert prog0.watched_count == 0
    assert prog0.total_count == 3
    assert prog0.resume_episode is None
    assert prog0.next_episode.id == ep1.id

    # Toggle saison 1 -> marque ep1 et ep2 vus
    all_watched = viewer_state.toggle_season_watched(mem_session, "JP", series.id, 1)
    assert all_watched is True
    prog1 = viewer_state.get_series_progress(mem_session, "JP", series.id, episodes)
    assert prog1.watched_count == 2
    assert prog1.next_episode.id == ep3.id

    # Reprise en cours sur S02E01 -> devient resume_episode prioritaire
    viewer_state.save_playback_position(
        mem_session,
        "JP",
        "episode",
        ep3.id,
        position_seconds=1110,
        duration_seconds=3600,
    )
    prog2 = viewer_state.get_series_progress(mem_session, "JP", series.id, episodes)
    assert prog2.resume_episode.id == ep3.id
    assert prog2.resume_position_seconds == 1110

    # Re-toggle saison 1 alors que tous vus -> les repasse en non vus
    all_watched_again = viewer_state.toggle_season_watched(
        mem_session, "JP", series.id, 1
    )
    assert all_watched_again is False
    prog3 = viewer_state.get_series_progress(mem_session, "JP", series.id, episodes)
    assert prog3.watched_count == 0


def test_list_in_progress_sorted_by_last_played_desc(mem_session: Session):
    now = utcnow()
    st_old = ViewerStateModel(
        viewer_name="JP",
        entity_type="movie",
        entity_id=1,
        position_seconds=600,
        duration_seconds=5000,
        last_played_at=now - timedelta(hours=3),
    )
    st_recent = ViewerStateModel(
        viewer_name="JP",
        entity_type="episode",
        entity_id=2,
        position_seconds=900,
        duration_seconds=3000,
        last_played_at=now - timedelta(minutes=5),
    )
    st_too_short = ViewerStateModel(
        viewer_name="JP",
        entity_type="movie",
        entity_id=3,
        position_seconds=10,
        last_played_at=now,
    )
    st_other_viewer = ViewerStateModel(
        viewer_name="Patricia",
        entity_type="movie",
        entity_id=4,
        position_seconds=800,
        last_played_at=now,
    )
    mem_session.add_all([st_old, st_recent, st_too_short, st_other_viewer])
    mem_session.commit()

    items = viewer_state.list_in_progress(mem_session, "JP", limit=10)
    assert [(i.entity_type, i.entity_id) for i in items] == [
        ("episode", 2),
        ("movie", 1),
    ]


def test_format_timestamp():
    assert viewer_state.format_timestamp(0) == "00:00"
    assert viewer_state.format_timestamp(65) == "01:05"
    assert viewer_state.format_timestamp(2535) == "42:15"
    assert viewer_state.format_timestamp(3661) == "1:01:01"


def test_migration_v16_creates_viewer_states_on_legacy_db(tmp_path, monkeypatch):
    """Une base existante en v15 reçoit la table viewer_states et passe en v16."""
    import sqlite3

    db_path = tmp_path / "v15.db"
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
    conn.execute("PRAGMA user_version = 15")
    conn.commit()
    conn.close()

    engine = create_engine(
        f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
    )
    monkeypatch.setattr(database, "_engine", engine)

    database._run_migrations()

    with engine.connect() as c:
        assert c.execute(text("PRAGMA user_version")).scalar_one() == 16
        cols = {r[1] for r in c.execute(text("PRAGMA table_info(viewer_states)")).all()}
        assert {
            "viewer_name",
            "entity_type",
            "entity_id",
            "watched",
            "personal_rating",
            "in_watchlist",
            "position_seconds",
            "duration_seconds",
            "last_played_at",
        } <= cols
