"""Tests unitaires Lot 4 (Étape 3) : filtres avancés et recherche rapide globale."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import MovieModel, SeriesModel
from src.web.app import app
from src.web.deps import templates


def _setup_db(tmp_path: Path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/filters_quick.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)

    with Session(engine) as s:
        m_recent_short = MovieModel(
            title="Petit Chef-d'Œuvre",
            year=2022,
            duration_seconds=5100,  # 85 min
            imdb_rating=8.4,
            director="Céline Sciamma",
            cast_json=json.dumps(["Noémie Merlant"]),
        )
        m_90s_long = MovieModel(
            title="Épopée 90s",
            year=1995,
            duration_seconds=9600,  # 160 min
            imdb_rating=7.5,
            director="Michael Mann",
            cast_json=json.dumps(["Al Pacino"]),
        )
        m_classic_low = MovieModel(
            title="Vieux Film",
            year=1968,
            duration_seconds=5400,  # 90 min
            vote_average=5.8,
            director="Jean-Luc Godard",
        )
        ser = SeriesModel(
            title="Série 2010s",
            year=2014,
            imdb_rating=8.9,
            director="Vince Gilligan",
            cast_json=json.dumps(["Bryan Cranston"]),
        )
        s.add_all([m_recent_short, m_90s_long, m_classic_low, ser])
        s.commit()
    return engine


def test_advanced_filters_min_rating_decade_and_max_duration(
    tmp_path: Path, monkeypatch
):
    _setup_db(tmp_path, monkeypatch)
    client = TestClient(app)

    # Note minimale >= 8
    r_rating = client.get("/library/?min_rating=8")
    assert r_rating.status_code == 200
    assert (
        "Petit Chef-d&#39;Œuvre" in r_rating.text
        or "Petit Chef-d'Œuvre" in r_rating.text
    )
    assert "Série 2010s" in r_rating.text
    assert "Épopée 90s" not in r_rating.text
    assert "Vieux Film" not in r_rating.text

    # Décennie 1990
    r_dec90 = client.get("/library/?decade=1990")
    assert r_dec90.status_code == 200
    assert "Épopée 90s" in r_dec90.text
    assert "Vieux Film" not in r_dec90.text
    assert "Série 2010s" not in r_dec90.text

    # Classiques (< 1980)
    r_classic = client.get("/library/?decade=classic")
    assert r_classic.status_code == 200
    assert "Vieux Film" in r_classic.text
    assert "Épopée 90s" not in r_classic.text

    # Durée max <= 90 min (films uniquement)
    r_dur = client.get("/library/?max_duration=90")
    assert r_dur.status_code == 200
    assert "Vieux Film" in r_dur.text
    assert "Épopée 90s" not in r_dur.text
    assert "Série 2010s" not in r_dur.text


def test_quick_search_endpoint_finds_movies_series_and_people_accent_insensitive(
    tmp_path: Path, monkeypatch
):
    _setup_db(tmp_path, monkeypatch)
    client = TestClient(app)

    # Requête trop courte -> vide / invite
    r_short = client.get("/library/quick-search?q=a")
    assert r_short.status_code == 200
    assert "Vieux Film" not in r_short.text

    # Recherche insensible aux accents sur titre film
    r_movie = client.get("/library/quick-search?q=epopee")
    assert r_movie.status_code == 200
    assert "Épopée 90s" in r_movie.text
    assert "/library/movies/" in r_movie.text

    # Recherche sur série
    r_ser = client.get("/library/quick-search?q=serie 2010")
    assert r_ser.status_code == 200
    assert "Série 2010s" in r_ser.text
    assert "/library/series/" in r_ser.text

    # Recherche sur personne (réalisateur / acteur)
    r_person = client.get("/library/quick-search?q=sciamma")
    assert r_person.status_code == 200
    assert "Céline Sciamma" in r_person.text
    assert "person=" in r_person.text


def test_quick_search_overlay_and_button_in_base_html():
    html = templates.get_template("base.html").render(
        request=None, get_player_profiles=lambda: {"profiles": [{"name": "Local"}]}
    )
    assert 'id="quick-search-overlay"' in html
    assert "/library/quick-search" in html
    assert "openQuickSearch" in html
