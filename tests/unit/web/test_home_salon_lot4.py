"""Tests unitaires Lot 4 (Étape 1) : écran d'accueil orienté Salon."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import EpisodeModel, MovieModel, SeriesModel
from src.services import viewer_state
from src.utils.helpers import utcnow
from src.web.app import app
from src.web.viewer import VIEWER_COOKIE_NAME


def _setup_db(tmp_path: Path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/home_salon.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia,Willow")
    return engine


def test_home_salon_displays_resume_watchlist_and_recent_additions_per_viewer(
    tmp_path: Path, monkeypatch
):
    engine = _setup_db(tmp_path, monkeypatch)
    now = utcnow()

    with Session(engine) as s:
        m_old = MovieModel(
            title="Old Classic",
            year=1975,
            duration_seconds=6000,
            created_at=now - timedelta(days=30),
        )
        m_new = MovieModel(
            title="Fresh Arrival",
            year=2025,
            duration_seconds=7200,
            imdb_rating=8.4,
            created_at=now - timedelta(hours=2),
        )
        ser = SeriesModel(
            title="Severance",
            year=2022,
            imdb_rating=8.7,
            created_at=now - timedelta(hours=1),
        )
        s.add_all([m_old, m_new, ser])
        s.commit()
        for obj in (m_old, m_new, ser):
            s.refresh(obj)

        ep = EpisodeModel(
            series_id=ser.id,
            season_number=1,
            episode_number=3,
            title="In Perpetuity",
            file_path="/video/sev_s01e03.mkv",
        )
        s.add(ep)
        s.commit()
        s.refresh(ep)

        # Patricia a un film en cours + un épisode en cours + un titre dans À voir
        viewer_state.save_playback_position(
            s, "Patricia", "movie", m_old.id, 1500, 6000
        )
        viewer_state.save_playback_position(s, "Patricia", "episode", ep.id, 900, 3600)
        viewer_state.toggle_watchlist(s, "Patricia", "movie", m_new.id)

    client_pat = TestClient(
        app, client=("192.168.1.42", 50000), cookies={VIEWER_COOKIE_NAME: "Patricia"}
    )
    client_jp = TestClient(
        app, client=("127.0.0.1", 50000), cookies={VIEWER_COOKIE_NAME: "JP"}
    )

    r_pat = client_pat.get("/")
    assert r_pat.status_code == 200
    html_pat = r_pat.text
    # Onglet Lectures en cours avec badge compteur "2" et mise en évidence (sans pousser le carrousel)
    assert "Lectures en cours" in html_pat
    assert '<span class="salon-tab-count">2</span>' in html_pat
    assert "salon-tab-resume-pending" in html_pat
    assert "salon-tab-disabled" not in html_pat
    # Section Ma liste À voir
    assert "Ma liste À voir" in html_pat
    assert "Fresh Arrival" in html_pat
    # Onglet Ajouts récents
    assert "Ajouts récents" in html_pat
    # Pas de bandeau admin pour le LAN
    assert "Importer les téléchargements" not in html_pat

    # Cliquer sur l'onglet Lectures en cours affiche film + épisode S01E03 et timestamps
    r_pat_resume = client_pat.get("/home-shelf?shelf=resume")
    assert r_pat_resume.status_code == 200
    assert "Old Classic" in r_pat_resume.text
    assert "25:00" in r_pat_resume.text
    assert "Severance" in r_pat_resume.text
    assert "S01E03" in r_pat_resume.text
    assert "15:00" in r_pat_resume.text

    # JP n'a aucune lecture en cours ni watchlist : onglet grisé, pas de badge ni Ma liste À voir
    r_jp = client_jp.get("/")
    assert r_jp.status_code == 200
    html_jp = r_jp.text
    tab_resume_jp = html_jp.split('id="tab-resume"')[1].split("</button>")[0]
    assert "salon-tab-count" not in tab_resume_jp
    assert "salon-tab-disabled" in tab_resume_jp
    assert "salon-tab-resume-pending" not in tab_resume_jp
    assert "Ma liste À voir" not in html_jp
    assert "Ajouts récents" in html_jp
    # Bandeau admin présent sur la machine maître
    assert "Importer les téléchargements" in html_jp
    assert "En attente" in html_jp
