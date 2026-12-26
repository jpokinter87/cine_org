"""Tests d'autonomie hors-ligne des assets critiques (HTMX servi localement)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from src.web.app import app

_TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "src" / "web" / "templates"


def test_htmx_est_servi_localement():
    client = TestClient(app, client=("127.0.0.1", 50000))
    resp = client.get("/static/vendor/htmx.min.js")
    assert resp.status_code == 200
    assert "htmx" in resp.text


def test_aucune_dependance_cdn_script_externe_dans_les_templates():
    for tpl in _TEMPLATES_DIR.rglob("*.html"):
        content = tpl.read_text(encoding="utf-8")
        assert "unpkg.com" not in content, f"CDN unpkg.com encore présent dans {tpl}"
        assert "cdn.jsdelivr.net" not in content, (
            f"CDN jsdelivr encore présent dans {tpl}"
        )
        assert "cdnjs.cloudflare.com" not in content, (
            f"CDN cdnjs encore présent dans {tpl}"
        )


def test_page_accueil_charge_htmx_local(tmp_path, monkeypatch):
    from sqlmodel import SQLModel, create_engine

    from src.infrastructure.persistence import database

    engine = create_engine(
        f"sqlite:///{tmp_path}/test.db", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)

    client = TestClient(app, client=("127.0.0.1", 50000))
    html = client.get("/").text
    assert "/static/vendor/htmx.min.js" in html
    assert "unpkg.com" not in html
