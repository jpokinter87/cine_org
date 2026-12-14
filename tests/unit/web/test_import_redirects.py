"""Tests : les anciennes pages redirigent vers /import, sans lien mort."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from src.web.routes import transfer, validation, workflow

TEMPLATES = Path(__file__).resolve().parents[3] / "src" / "web" / "templates"


@pytest.fixture
def client():
    app = FastAPI()
    for mod in (workflow, validation, transfer):
        app.include_router(mod.router)
    return TestClient(app)


@pytest.mark.parametrize(
    "url", ["/workflow/", "/validation/", "/validation/abc", "/transfer/"]
)
def test_anciennes_pages_redirigent_vers_import(client, url):
    resp = client.get(url, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/import"


def test_aucun_lien_vers_les_anciennes_pages():
    """Ni la navigation ni les gabarits ne pointent vers une page retirée."""
    dead = re.compile(r'href="/(workflow|validation|transfer)(/[^"{]*)?"')
    offenders = [
        f"{p.relative_to(TEMPLATES)} : {m.group(0)}"
        for p in TEMPLATES.rglob("*.html")
        for m in dead.finditer(p.read_text())
    ]
    assert offenders == []


def test_navigation_pointe_vers_import():
    base = (TEMPLATES / "base.html").read_text()
    assert 'href="/import"' in base
