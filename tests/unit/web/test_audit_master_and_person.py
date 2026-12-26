"""Audit M14 : modifications réservées à la machine maître, acteur accentué."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import MovieModel, SeriesModel


@pytest.fixture
def app(tmp_path, monkeypatch):
    from src.web.app import app

    engine = create_engine(
        f"sqlite:///{tmp_path}/test.db", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    with Session(engine) as session:
        for model in (MovieModel, SeriesModel):
            row = model(title=f"Fiche {model.__name__}", year=2020)
            row.cast = ["Cécile de France"]
            session.add(row)
        session.commit()
    return app


@pytest.mark.parametrize(
    ("url", "data"),
    [
        ("/library/movies/1/reassociate", {"tmdb_id": "1"}),
        ("/library/series/1/reassociate", {"tmdb_id": "1"}),
        ("/library/movies/1/edit", {}),
        ("/duplicates/whitelist-add", {"tmdb_id": 1}),
        ("/duplicates/whitelist-remove", {"tmdb_id": 1}),
    ],
)
def test_modification_refusee_d_un_autre_poste(app, url, data):
    remote = TestClient(app, client=("192.168.1.42", 41806))
    assert remote.post(url, data=data).status_code == 403


def test_boutons_de_modification_masques_d_un_autre_poste(app):
    page = "/library/movies/1"
    local = TestClient(app, client=("127.0.0.1", 41806))
    remote = TestClient(app, client=("192.168.1.42", 41806))
    assert "Modifier la fiche" in local.get(page).text
    assert "Modifier la fiche" not in remote.get(page).text


@pytest.mark.parametrize("role", ["actor", ""])
def test_acteur_accentue_retrouve(app, role):
    client = TestClient(app)
    params = {"person": "Cécile de France", "person_role": role}
    html = client.get("/library/", params=params).text
    assert "Fiche MovieModel" in html
    assert "Fiche SeriesModel" in html


def test_doublons_sans_boutons_reserves_d_un_autre_poste(app):
    with Session(database._engine) as session:
        for name in ("a", "b"):
            session.add(MovieModel(title="Dune", tmdb_id=7, file_path=f"/s/{name}.mkv"))
        session.commit()
    pages = [
        TestClient(app, client=(host, 41806)).get("/duplicates/").text
        for host in ("127.0.0.1", "192.168.1.42")
    ]
    assert ["whitelist-add" in page for page in pages] == [True, False]
    assert ['class="dup-btn-trash"' in page for page in pages] == [True, False]
    assert ["movies/2/reassociate" in page for page in pages] == [True, False]
