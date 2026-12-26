"""Tests : les confirmations passent par la modale maison, pas par confirm() natif."""

from __future__ import annotations

from pathlib import Path

from test_import_item import _cand, _pv

from src.web.deps import templates

_WEB = Path(__file__).resolve().parents[3] / "src" / "web"


def test_la_modale_est_chargee_sur_toutes_les_pages(make_client):
    p = _pv("p1", "Alpha.2020.mkv", [_cand("1", "Alpha", 2020)])
    client, _, _ = make_client([p])
    html = client.get("/import").text
    assert "/static/js/confirm_dialog.js" in html


def test_ranger_est_une_confirmation_primaire():
    html = templates.get_template("import/_footer.html").render(
        counts={"ready": 4, "arbitrate": 0, "duplicate": 10}, oob=False
    )
    assert 'data-confirm-tone="primary"' in html
    assert 'data-confirm-ok="Ranger"' in html
    assert "Les 10 autres restent en attente." in html


def test_aucun_popup_natif_dans_le_front():
    """alert()/confirm()/prompt() natifs ne respectent pas la charte graphique."""
    import re

    native = re.compile(r"(?<![\w.])(alert|confirm|prompt)\(")
    offenders = []
    for f in list(_WEB.rglob("*.js")) + list(_WEB.rglob("*.html")):
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("//", 1)[0]
            if native.search(code):
                offenders.append(f"{f.name}:{n}")
    assert not offenders
