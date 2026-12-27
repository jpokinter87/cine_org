"""Tests des ajustements ergonomiques issus de la recette (bande-annonce, glow, densité, accueil 10 jaquettes)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence.models import MovieModel, SeriesModel
from src.web.app import app
from src.web.routes import home as home_routes
from src.web.routes.library import detail as detail_routes


def _make_engine(tmp_path: Path):
    db_path = tmp_path / "ux_polish.db"
    engine = create_engine(f"sqlite:///{db_path}")
    SQLModel.metadata.create_all(engine)
    return engine


def test_home_shelf_limits_to_10_posters_for_all_modes(tmp_path, monkeypatch):
    """L'écran d'accueil affiche 10 jaquettes maximum (2 rangées de 5) dans chaque onglet."""
    engine = _make_engine(tmp_path)
    base_dt = datetime(2026, 1, 1, 12, 0, 0)
    with Session(engine) as session:
        for i in range(15):
            session.add(
                MovieModel(
                    title=f"Film Test {i:02d}",
                    year=2010 + i,
                    tmdb_id=1000 + i,
                    created_at=base_dt + timedelta(days=i),
                    vote_average=7.5,
                )
            )
        session.commit()

    from contextlib import contextmanager

    @contextmanager
    def _fake_scope(*_args, **_kwargs):
        with Session(engine) as s:
            yield s

    monkeypatch.setattr(home_routes, "session_scope", _fake_scope)

    client = TestClient(app)
    for shelf in ("recent", "releases", "surprise"):
        resp = client.get(f"/home-shelf?shelf={shelf}")
        assert resp.status_code == 200
        assert resp.text.count('class="lib-card salon-card"') == 10


def test_trailer_button_is_above_play_button_in_poster_actions(tmp_path, monkeypatch):
    """Le bouton Bande-annonce est placé sous la jaquette juste au-dessus de Visionner."""
    engine = _make_engine(tmp_path)
    with Session(engine) as session:
        movie = MovieModel(
            title="Inception",
            year=2010,
            tmdb_id=27205,
            file_path="/storage/Films/Inception.mkv",
        )
        series = SeriesModel(
            title="The Expanse",
            year=2015,
            tmdb_id=63639,
        )
        session.add(movie)
        session.add(series)
        session.commit()
        session.refresh(movie)
        session.refresh(series)
        movie_id = movie.id
        series_id = series.id

    from contextlib import contextmanager

    @contextmanager
    def _fake_scope(*_args, **_kwargs):
        with Session(engine) as s:
            yield s

    monkeypatch.setattr(detail_routes, "session_scope", _fake_scope)

    client = TestClient(app)

    # Fiche film : Bande-annonce présent dans .lib-detail-poster-actions AVANT le bouton Visionner
    resp_m = client.get(f"/library/movies/{movie_id}")
    assert resp_m.status_code == 200
    html_m = resp_m.text
    actions_start = html_m.index('class="lib-detail-poster-actions"')
    personal_start = html_m.index('class="lib-detail-personal"')
    poster_actions_block = html_m[actions_start:personal_start]
    assert 'class="trailer-trigger-btn"' in poster_actions_block
    assert "Visionner" in poster_actions_block
    assert poster_actions_block.index(
        'class="trailer-trigger-btn"'
    ) < poster_actions_block.index("Visionner")
    # Et absent de .lib-detail-personal
    personal_end = html_m.index("</div>", html_m.index('id="rating-zone"'))
    assert 'class="trailer-trigger-btn"' not in html_m[personal_start:personal_end]

    # Fiche série : Bande-annonce aussi dans .lib-detail-poster-actions
    resp_s = client.get(f"/library/series/{series_id}")
    assert resp_s.status_code == 200
    html_s = resp_s.text
    s_actions_start = html_s.index('class="lib-detail-poster-actions"')
    s_personal_start = html_s.index('class="lib-detail-personal"')
    assert 'class="trailer-trigger-btn"' in html_s[s_actions_start:s_personal_start]


def test_trailer_modal_supports_keyboard_seek_and_detail_guards():
    """La modale bande-annonce active enablejsapi=1 + flèches clavier, et les fiches la protègent."""
    root = Path(__file__).resolve().parents[3]
    modal_html = (root / "src/web/templates/library/_trailer_modal.html").read_text(
        encoding="utf-8"
    )
    assert "enablejsapi=1" in modal_html
    assert "ArrowRight" in modal_html
    assert "ArrowLeft" in modal_html
    assert "'seekTo'" in modal_html
    assert "closeTrailerModal" in modal_html

    for tpl_name in ("movie_detail.html", "series_detail.html"):
        tpl = (root / "src/web/templates/library" / tpl_name).read_text(
            encoding="utf-8"
        )
        assert ".trailer-overlay" in tpl


def test_similar_title_glow_and_compact_detail_css():
    """Le titre « Dans votre vidéothèque » a un effet glow et les fiches sont compactées."""
    root = Path(__file__).resolve().parents[3]
    similar_html = (root / "src/web/templates/library/_similar_items.html").read_text(
        encoding="utf-8"
    )
    assert 'id="lib-similar-title"' in similar_html
    assert "surprise-glow" in similar_html

    css = (root / "src/web/static/css/style.css").read_text(encoding="utf-8")
    assert ".lib-similar-title.surprise-glow" in css
    assert "animation: surpriseReveal" in css
    assert ".content:has(.library-detail-page)" in css
