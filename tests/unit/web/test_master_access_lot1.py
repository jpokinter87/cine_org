"""Tests du contrôle d'accès machine maître (Lot 1 — point 2.2).

Vérifie :
- Refus 403 hors machine maître sur /config, /import, /quality confirm,
  /workflow anomalies, /transfer resolve-conflict, /validation play.
- /share reste accessible sur le LAN (partage depuis téléphone Android).
- La barre de navigation et la page d'accueil masquent les entrées
  d'administration pour les navigateurs du foyer (non-maître).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, create_engine

from src.infrastructure.persistence import database


@pytest.fixture
def web_app(tmp_path, monkeypatch):
    from src.web.app import app

    engine = create_engine(
        f"sqlite:///{tmp_path}/test.db", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    return app


@pytest.mark.parametrize(
    ("method", "url", "data"),
    [
        ("GET", "/config", None),
        ("POST", "/config", {"min_file_size_mb": "100"}),
        ("POST", "/config/player-profiles/active", {"name": "Local"}),
        ("POST", "/config/player-profiles/add", {"name": "Test", "type": "mpv"}),
        (
            "POST",
            "/config/player-profiles/Local/edit",
            {"name": "Local", "type": "mpv"},
        ),
        ("POST", "/config/player-profiles/Test/delete", None),
        ("GET", "/import", None),
        (
            "POST",
            "/import/item/1/choose",
            {"candidate_id": "1", "source": "tmdb", "title": "X"},
        ),
        ("POST", "/import/item/1/ignore", None),
        ("POST", "/import/item/1/credits", None),
        ("POST", "/import/item/1/change", None),
        ("POST", "/import/duplicate", {"title": "X", "choice": "skip"}),
        ("POST", "/import/store", None),
        ("POST", "/import/scan", None),
        ("POST", "/import/split", {"tvdb_id": "1", "season": "1"}),
        (
            "POST",
            "/quality/suspicious/confirm",
            {"entity_type": "movie", "entity_id": "1"},
        ),
        ("POST", "/workflow/anomalies/accept", {"tvdb_id": "1", "season": "1"}),
        ("POST", "/workflow/anomalies/dismiss", {"tvdb_id": "1", "season": "1"}),
        ("POST", "/workflow/anomalies/trash", {"tvdb_id": "1", "season": "1"}),
        ("POST", "/transfer/resolve-conflict", {"choice": "skip"}),
        ("POST", "/validation/1/play", None),
    ],
)
def test_routes_admin_refusees_hors_machine_maitre(web_app, method, url, data):
    remote = TestClient(web_app, client=("192.168.1.42", 41806))
    if method == "GET":
        resp = remote.get(url)
    else:
        resp = remote.post(url, data=data or {})
    assert resp.status_code == 403, f"{method} {url} aurait dû renvoyer 403"


def test_partage_jellyfin_reste_accessible_sur_le_lan(web_app):
    """/share reste autorisé depuis un appareil du LAN (ex. téléphone Android)."""
    fake_share_service = MagicMock()
    fake_share_service.start_share = AsyncMock()
    fake_share_service.stop_share = AsyncMock()
    fake_container = MagicMock()
    fake_container.share_service.return_value = fake_share_service
    web_app.state.container = fake_container

    remote = TestClient(web_app, client=("192.168.1.42", 41806))
    assert remote.post("/share/movies/1").status_code == 200
    assert remote.post("/share/stop").status_code == 200


def test_navigation_et_accueil_masquent_admin_hors_machine_maitre(web_app):
    local = TestClient(web_app, client=("127.0.0.1", 41806))
    remote = TestClient(web_app, client=("192.168.1.42", 41806))

    home_local = local.get("/").text
    home_remote = remote.get("/").text

    # Machine maître : liens d'administration visibles
    for marker in (
        'href="/import"',
        'href="/quality"',
        'href="/maintenance"',
        'href="/config"',
        "En attente",
        "Importer les téléchargements",
    ):
        assert marker in home_local, (
            f"{marker!r} devrait être visible sur la machine maître"
        )

    # Poste du foyer : liens d'administration masqués, consultation présente
    for marker in (
        'href="/import"',
        'href="/quality"',
        'href="/maintenance"',
        'href="/config"',
        "En attente",
        "Importer les téléchargements",
    ):
        assert marker not in home_remote, (
            f"{marker!r} ne devrait pas être visible pour le foyer"
        )

    for visible in ('href="/library"', 'href="/library/collections"', "Surprends-moi"):
        assert visible in home_remote
