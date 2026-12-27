"""Tests TDD des 2 bugs remontés en recette (parties 1 & 2) :
1. Synchronisation bidirectionnelle Vu/Non-vu entre une série et tous ses épisodes.
2. Décalage des badges qualité quand le badge « À voir » est présent sur une jaquette.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import EpisodeModel, SeriesModel
from src.services import viewer_state
from src.web.app import app
from src.web.viewer import VIEWER_COOKIE_NAME


def _seed_series(session: Session) -> tuple[SeriesModel, list[EpisodeModel]]:
    series = SeriesModel(title="The Expanse", year=2015)
    session.add(series)
    session.commit()
    session.refresh(series)

    eps = [
        EpisodeModel(
            series_id=series.id,
            season_number=1,
            episode_number=1,
            title="Dulcinea",
            file_path="/video/s01e01.mkv",
        ),
        EpisodeModel(
            series_id=series.id,
            season_number=1,
            episode_number=2,
            title="The Big Empty",
            file_path="/video/s01e02.mkv",
        ),
        EpisodeModel(
            series_id=series.id,
            season_number=2,
            episode_number=1,
            title="Safe",
            file_path="/video/s02e01.mkv",
        ),
    ]
    session.add_all(eps)
    session.commit()
    for ep in eps:
        session.refresh(ep)
    return series, eps


def test_series_toggle_watched_propagates_to_all_episodes_both_ways(
    tmp_path: Path, monkeypatch
):
    engine = create_engine(f"sqlite:///{tmp_path}/series_sync.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia")

    with Session(engine) as s:
        series, eps = _seed_series(s)
        # Patricia a vu l'épisode 1 — ne doit pas être affectée par JP
        viewer_state.toggle_watched(s, "Patricia", "episode", eps[0].id)

        # JP marque la série entière comme Vue -> tous les épisodes de toutes les saisons passent Vu
        st_on = viewer_state.toggle_watched(s, "JP", "series", series.id)
        assert st_on.watched is True
        prog_on = viewer_state.get_series_progress(s, "JP", series.id, eps)
        assert prog_on.watched_count == 3
        assert prog_on.total_count == 3

        # JP repasse la série en Non vue -> tous les épisodes repassent Non vu
        st_off = viewer_state.toggle_watched(s, "JP", "series", series.id)
        assert st_off.watched is False
        prog_off = viewer_state.get_series_progress(s, "JP", series.id, eps)
        assert prog_off.watched_count == 0

        # Patricia n'a pas été touchée
        assert (
            viewer_state.get_state(s, "Patricia", "episode", eps[0].id).watched is True
        )


def test_episode_and_season_toggles_keep_series_watched_in_sync(
    tmp_path: Path, monkeypatch
):
    engine = create_engine(f"sqlite:///{tmp_path}/ep_sync.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia")

    with Session(engine) as s:
        series, eps = _seed_series(s)

        # Marquer saison 1 puis épisode S02E01 -> 3/3 vus -> la série devient automatiquement Vue
        viewer_state.toggle_season_watched(s, "JP", series.id, 1)
        assert viewer_state.get_state(s, "JP", "series", series.id).watched is False

        viewer_state.toggle_watched(s, "JP", "episode", eps[2].id)
        assert viewer_state.get_state(s, "JP", "series", series.id).watched is True
        s.refresh(series)
        assert series.watched is True

        # Décocher un seul épisode -> la série repasse automatiquement Non vue
        viewer_state.toggle_watched(s, "JP", "episode", eps[0].id)
        assert viewer_state.get_state(s, "JP", "series", series.id).watched is False
        s.refresh(series)
        assert series.watched is False


def test_series_toggle_watched_route_refreshes_page(tmp_path: Path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/series_route_sync.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia")

    with Session(engine) as s:
        series, eps = _seed_series(s)
        series_id = series.id

    client = TestClient(app, cookies={VIEWER_COOKIE_NAME: "JP"})
    resp = client.post(f"/library/series/{series_id}/toggle-watched")
    assert resp.status_code == 200
    assert resp.headers.get("HX-Refresh") == "true"

    detail = client.get(f"/library/series/{series_id}")
    assert "3 / 3 épisodes vus (100 %)" in detail.text


def test_watchlist_badge_shifts_quality_badges_in_css():
    css = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "web"
        / "static"
        / "css"
        / "style.css"
    ).read_text(encoding="utf-8")
    assert ".lib-card-poster:has(.lib-card-watchlist) .lib-card-quality" in css
