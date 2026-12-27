"""Tests TDD : position/visibilité de la loupe et recherche multi-critères dans l'overlay."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import MovieModel, SeriesModel
from src.services import viewer_state
from src.web.app import app
from src.web.deps import templates
from src.web.viewer import VIEWER_COOKIE_NAME


def test_loupe_is_placed_immediately_before_bibliotheque_in_nav():
    html = templates.get_template("base.html").render(
        request=None, get_player_profiles=lambda: {"profiles": [{"name": "Local"}]}
    )
    nav = html.split("</nav>")[0]
    idx_loupe = nav.index("qs-trigger-btn")
    idx_biblio = nav.index('href="/library"')
    assert idx_loupe < idx_biblio


def test_quick_search_overlay_exposes_complex_filters_and_library_submit():
    html = templates.get_template("base.html").render(
        request=None, get_player_profiles=lambda: {"profiles": [{"name": "Local"}]}
    )
    overlay = html.split('id="quick-search-overlay"')[1].split("</form>")[0]
    for field in (
        'action="/library/"',
        'name="type"',
        'name="min_rating"',
        'name="decade"',
        'name="max_duration"',
        'name="unwatched"',
        'name="watchlist"',
    ):
        assert field in overlay


def test_quick_search_endpoint_filters_without_text_query(tmp_path: Path, monkeypatch):
    """Sélectionner des critères (sans texte) renvoie des résultats filtrés instantanément."""
    engine = create_engine(f"sqlite:///{tmp_path}/qs_complex.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia")

    with Session(engine) as s:
        m_match = MovieModel(
            title="Chef-d'oeuvre 90s",
            year=1994,
            duration_seconds=5400,  # 90 min
            imdb_rating=8.6,
        )
        m_too_long = MovieModel(
            title="Long 90s",
            year=1995,
            duration_seconds=10800,  # 180 min
            imdb_rating=8.5,
        )
        m_watched = MovieModel(
            title="Déjà vu 90s",
            year=1996,
            duration_seconds=5000,
            imdb_rating=8.9,
        )
        ser = SeriesModel(title="Série 90s", year=1997, imdb_rating=8.7)
        s.add_all([m_match, m_too_long, m_watched, ser])
        s.commit()
        for obj in (m_match, m_too_long, m_watched, ser):
            s.refresh(obj)
        viewer_state.toggle_watched(s, "JP", "movie", m_watched.id)

    client = TestClient(app, cookies={VIEWER_COOKIE_NAME: "JP"})
    resp = client.get(
        "/library/quick-search?q=&type=movie&decade=1990&min_rating=8&max_duration=120&unwatched=1"
    )
    assert resp.status_code == 200
    assert "Chef-d&#39;oeuvre 90s" in resp.text or "Chef-d'oeuvre 90s" in resp.text
    assert "Long 90s" not in resp.text
    assert "Déjà vu 90s" not in resp.text
    assert "Série 90s" not in resp.text
    # Le lien « Voir tous les résultats » conserve bien les filtres
    assert "decade=1990" in resp.text
    assert "min_rating=8" in resp.text
