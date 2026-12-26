"""Tests unitaires Lot 3 (Étape 4) : UI profils spectateurs, épisodes, À voir et reprise."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import EpisodeModel, MovieModel, SeriesModel
from src.services import viewer_state
from src.web.app import app
from src.web.deps import templates
from src.web.viewer import VIEWER_COOKIE_NAME


def _setup_db(tmp_path: Path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/ui_lot3.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia,Willow")
    return engine


def test_base_html_renders_spectator_selector_even_without_request(monkeypatch):
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia,Willow")
    html = templates.get_template("base.html").render(
        request=None, get_player_profiles=lambda: {"profiles": [{"name": "Local"}]}
    )
    nav = html.split("</nav>")[0]
    assert 'id="spectator-select"' in nav
    assert "/viewer/select" in nav
    for name in ("JP", "Patricia", "Willow"):
        assert f'<option value="{name}"' in nav


def test_movie_detail_watchlist_resume_and_viewer_isolation(
    tmp_path: Path, monkeypatch
):
    engine = _setup_db(tmp_path, monkeypatch)
    video = tmp_path / "inception.mkv"
    video.write_bytes(b"v")

    with Session(engine) as s:
        movie = MovieModel(
            title="Inception",
            year=2010,
            duration_seconds=8880,
            file_path=str(video),
        )
        s.add(movie)
        s.commit()
        s.refresh(movie)
        movie_id = movie.id
        # Patricia a une reprise à 42:15 (2535s)
        viewer_state.save_playback_position(
            s, "Patricia", "movie", movie_id, 2535, 8880
        )

    client_pat = TestClient(app, cookies={VIEWER_COOKIE_NAME: "Patricia"})
    client_jp = TestClient(app, cookies={VIEWER_COOKIE_NAME: "JP"})

    # Patricia voit le bandeau de reprise et le bouton À voir
    r_pat = client_pat.get(f"/library/movies/{movie_id}")
    assert r_pat.status_code == 200
    assert "42:15" in r_pat.text
    assert "Reprendre" in r_pat.text
    assert "Depuis le début" in r_pat.text
    assert f"/library/movies/{movie_id}/toggle-watchlist" in r_pat.text

    # JP ne voit PAS le bandeau de reprise de Patricia
    r_jp = client_jp.get(f"/library/movies/{movie_id}")
    assert r_jp.status_code == 200
    assert "42:15" not in r_jp.text

    # Patricia ajoute le film à sa liste « À voir » et le marque vu
    r_wl = client_pat.post(f"/library/movies/{movie_id}/toggle-watchlist")
    assert r_wl.status_code == 200
    assert "Dans ma liste" in r_wl.text or "watchlist-active" in r_wl.text

    r_w = client_pat.post(f"/library/movies/{movie_id}/toggle-watched")
    assert r_w.status_code == 200
    assert "Déjà vu" in r_w.text

    # JP reste « Non vu » et hors liste « À voir »
    r_jp_after = client_jp.get(f"/library/movies/{movie_id}")
    assert "Non vu" in r_jp_after.text
    assert "watchlist-active" not in r_jp_after.text


def test_series_detail_progress_episode_and_season_watched(tmp_path: Path, monkeypatch):
    engine = _setup_db(tmp_path, monkeypatch)
    f1 = tmp_path / "s01e01.mkv"
    f2 = tmp_path / "s01e02.mkv"
    f1.write_bytes(b"1")
    f2.write_bytes(b"2")

    with Session(engine) as s:
        series = SeriesModel(title="Severance", year=2022)
        s.add(series)
        s.commit()
        s.refresh(series)
        ep1 = EpisodeModel(
            series_id=series.id,
            season_number=1,
            episode_number=1,
            title="Good News",
            file_path=str(f1),
        )
        ep2 = EpisodeModel(
            series_id=series.id,
            season_number=1,
            episode_number=2,
            title="Half Loop",
            file_path=str(f2),
        )
        s.add_all([ep1, ep2])
        s.commit()
        s.refresh(ep1)
        s.refresh(ep2)
        series_id, ep1_id, ep2_id = series.id, ep1.id, ep2.id

    client = TestClient(app, cookies={VIEWER_COOKIE_NAME: "Willow"})

    # Toggle ep1 vu
    r_ep = client.post(f"/library/episodes/{ep1_id}/toggle-watched")
    assert r_ep.status_code == 200
    assert "ep-watched-active" in r_ep.text

    # Reprise en cours sur ep2 à 18:30 (1110s)
    with Session(engine) as s:
        viewer_state.save_playback_position(s, "Willow", "episode", ep2_id, 1110, 3600)

    r_detail = client.get(f"/library/series/{series_id}")
    assert r_detail.status_code == 200
    assert "1 / 2" in r_detail.text
    assert "S01E02" in r_detail.text
    assert "18:30" in r_detail.text
    assert f"/library/series/{series_id}/toggle-watchlist" in r_detail.text
    assert f"/library/series/{series_id}/seasons/1/toggle-watched" in r_detail.text

    # Toggle toute la saison 1 -> 2 / 2 vus
    r_season = client.post(f"/library/series/{series_id}/seasons/1/toggle-watched")
    assert r_season.status_code == 200
    with Session(engine) as s:
        assert viewer_state.get_state(s, "Willow", "episode", ep1_id).watched is True
        assert viewer_state.get_state(s, "Willow", "episode", ep2_id).watched is True


def test_library_browse_watchlist_and_unwatched_are_viewer_scoped(
    tmp_path: Path, monkeypatch
):
    engine = _setup_db(tmp_path, monkeypatch)

    with Session(engine) as s:
        m1 = MovieModel(title="Alpha Film", year=2020)
        m2 = MovieModel(title="Beta Film", year=2021)
        ser = SeriesModel(title="Gamma Serie", year=2022)
        s.add_all([m1, m2, ser])
        s.commit()
        for obj in (m1, m2, ser):
            s.refresh(obj)
        # JP a vu m1 ; Patricia a mis m2 et ser dans « À voir »
        viewer_state.toggle_watched(s, "JP", "movie", m1.id)
        viewer_state.toggle_watchlist(s, "Patricia", "movie", m2.id)
        viewer_state.toggle_watchlist(s, "Patricia", "series", ser.id)

    client_jp = TestClient(app, cookies={VIEWER_COOKIE_NAME: "JP"})
    client_pat = TestClient(app, cookies={VIEWER_COOKIE_NAME: "Patricia"})

    # Filtre Non-vus pour JP : Alpha Film masqué, Beta Film visible
    r_jp_unw = client_jp.get("/library/?unwatched=1")
    assert r_jp_unw.status_code == 200
    assert "Alpha Film" not in r_jp_unw.text
    assert "Beta Film" in r_jp_unw.text

    # Filtre Non-vus pour Patricia : Alpha Film EST visible (elle ne l'a pas vu !)
    r_pat_unw = client_pat.get("/library/?unwatched=1")
    assert r_pat_unw.status_code == 200
    assert "Alpha Film" in r_pat_unw.text
    assert "Beta Film" in r_pat_unw.text

    # Filtre À voir pour Patricia : uniquement Beta Film et Gamma Serie
    r_pat_wl = client_pat.get("/library/?watchlist=1")
    assert r_pat_wl.status_code == 200
    assert "Alpha Film" not in r_pat_wl.text
    assert "Beta Film" in r_pat_wl.text
    assert "Gamma Serie" in r_pat_wl.text

    # Filtre À voir pour JP : vide
    r_jp_wl = client_jp.get("/library/?watchlist=1")
    assert r_jp_wl.status_code == 200
    assert "Alpha Film" not in r_jp_wl.text
    assert "Beta Film" not in r_jp_wl.text
    assert "Gamma Serie" not in r_jp_wl.text
