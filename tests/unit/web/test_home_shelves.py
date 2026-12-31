"""Tests TDD pour les 3 modes de la vitrine d'accueil (Ajouts récents, Sorties récentes, Surprends-moi)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import MovieModel, SeriesModel
from src.services import viewer_state
from src.utils.helpers import utcnow
from src.web.app import app
from src.web.viewer import VIEWER_COOKIE_NAME


def _setup_db(tmp_path: Path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/home_shelves.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia")

    now = utcnow()
    with Session(engine) as s:
        # Film ancien sorti en 1972 mais ajouté très récemment en base
        m_old_added_last = MovieModel(
            title="Le Parrain",
            year=1972,
            imdb_rating=9.2,
            created_at=now - timedelta(minutes=5),
        )
        # Film sorti en 2025 mais ajouté il y a 10 jours (et déjà vu par JP)
        m_2025 = MovieModel(
            title="Sortie 2025",
            year=2025,
            imdb_rating=8.1,
            created_at=now - timedelta(days=10),
        )
        # Série sortie en 2024, non vue par JP
        ser_2024 = SeriesModel(
            title="Série 2024",
            year=2024,
            imdb_rating=8.5,
            created_at=now - timedelta(days=5),
        )
        s.add_all([m_old_added_last, m_2025, ser_2024])
        s.commit()
        for obj in (m_old_added_last, m_2025, ser_2024):
            s.refresh(obj)
        viewer_state.toggle_watched(s, "JP", "movie", m_2025.id)
    return engine


def test_home_shelf_tabs_default_recent_and_switch_to_releases(
    tmp_path: Path, monkeypatch
):
    _setup_db(tmp_path, monkeypatch)
    client = TestClient(app, cookies={VIEWER_COOKIE_NAME: "JP"})

    # Par défaut sur / : onglet Ajouts récents, Le Parrain arrive avant Sortie 2025
    r_home = client.get("/")
    assert r_home.status_code == 200
    body = r_home.text
    assert "Ajouts récents" in body
    assert "Sorties récentes" in body
    assert "Surprends-moi" in body
    assert body.index("Le Parrain") < body.index("Sortie 2025")

    # Bascule sur Sorties récentes via /home-shelf -> pose le cookie et trie par year DESC
    r_rel = client.get("/home-shelf?shelf=releases")
    assert r_rel.status_code == 200
    assert r_rel.cookies.get("cineorg_home_shelf") == "releases"
    rel_html = r_rel.text
    assert (
        rel_html.index("Sortie 2025")
        < rel_html.index("Série 2024")
        < rel_html.index("Le Parrain")
    )
    assert (
        "/library/?sort=year&amp;order=desc" in rel_html
        or "/library/?sort=year&order=desc" in rel_html
    )

    # Retour sur / : le choix Sorties récentes est mémorisé par le cookie
    r_home2 = client.get("/")
    assert r_home2.status_code == 200
    assert r_home2.text.index("Sortie 2025") < r_home2.text.index("Le Parrain")


def test_home_shelf_surprise_excludes_watched_for_active_viewer(
    tmp_path: Path, monkeypatch
):
    _setup_db(tmp_path, monkeypatch)
    client_jp = TestClient(app, cookies={VIEWER_COOKIE_NAME: "JP"})
    client_pat = TestClient(app, cookies={VIEWER_COOKIE_NAME: "Patricia"})

    # Pour JP, Sortie 2025 est déjà vu -> la sélection Surprends-moi propose les non-vus
    r_jp = client_jp.get("/home-shelf?shelf=surprise")
    assert r_jp.status_code == 200
    assert "Sortie 2025" not in r_jp.text
    assert "Le Parrain" in r_jp.text
    assert "Série 2024" in r_jp.text
    assert "Autre sélection" in r_jp.text

    # Pour Patricia (qui n'a rien vu), Sortie 2025 est éligible
    r_pat = client_pat.get("/home-shelf?shelf=surprise")
    assert r_pat.status_code == 200
    assert "Sortie 2025" in r_pat.text


def test_home_shelf_refreshes_on_bfcache_and_visibility_without_rerolling_surprise(
    tmp_path: Path, monkeypatch
):
    _setup_db(tmp_path, monkeypatch)
    client = TestClient(app, cookies={VIEWER_COOKIE_NAME: "JP"})

    r_home = client.get("/")
    assert r_home.status_code == 200
    body = r_home.text
    assert 'data-shelf="recent"' in body
    assert "homeShelfRefresh from:body" in body
    assert "pageshow" in body
    assert "visibilitychange" in body
    assert "=== 'surprise'" in body

    for shelf in ("recent", "releases", "surprise", "resume"):
        resp = client.get(f"/home-shelf?shelf={shelf}")
        assert resp.status_code == 200
        assert f'data-shelf="{shelf}"' in resp.text
