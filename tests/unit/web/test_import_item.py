"""Tests de l'arbitrage en place dans l'écran Import (/import/item/...).

La fixture ``make_client`` et le faux service sont dans conftest.py.
"""

from __future__ import annotations

from pathlib import Path

from src.core.entities.video import PendingValidation, ValidationStatus, VideoFile


def _pv(pid, filename, cands):
    return PendingValidation(
        id=pid,
        video_file=VideoFile(id=pid, path=Path(f"/dl/{filename}"), filename=filename),
        candidates=cands,
    )


def _cand(cid, title, year, source="tmdb", score=70.0):
    return {"id": cid, "title": title, "year": year, "source": source, "score": score}


def test_detail_d_un_fichier_a_arbitrer(make_client):
    p = _pv("p1", "Le.Proces.2024.mkv", [_cand("1", "Le Procès", 2024)])
    client, _, _ = make_client([p])
    html = client.get("/import/item/p1").text
    assert "Le.Proces.2024.mkv" in html
    assert "Le Procès" in html
    assert 'hx-post="/import/item/p1/choose"' in html
    assert 'id="import-item"' in html
    assert "Choisir · 1" in html


def test_fichier_inconnu_renvoie_la_vue_d_ensemble(make_client):
    client, _, _ = make_client([])
    resp = client.get("/import/item/nope")
    assert resp.status_code == 200
    assert "Vue d'ensemble" in resp.text


def test_choisir_enchaine_sur_le_suivant_puis_la_vue_d_ensemble(make_client):
    p1 = _pv("p1", "Alpha.2020.mkv", [_cand("1", "Alpha", 2020)])
    p2 = _pv("p2", "Beta.2021.mkv", [_cand("2", "Beta", 2021)])
    client, service, stale = make_client([p1, p2])

    resp = client.post(
        "/import/item/p1/choose",
        data={"candidate_id": "1", "source": "tmdb", "title": "Alpha", "year": "2020"},
    )
    assert service.validated_calls == [("p1", "1")]
    assert stale, "le lot doit être marqué périmé"
    assert 'id="import-item"' in resp.text
    assert "Beta.2021.mkv" in resp.text

    resp = client.post(
        "/import/item/p2/choose",
        data={"candidate_id": "2", "source": "tmdb", "title": "Beta", "year": "2021"},
    )
    assert 'id="import-item"' not in resp.text
    assert "Vue d'ensemble" in resp.text


def test_choisir_un_episode_valide_toute_la_serie(make_client):
    c = _cand("81189", "Breaking Bad", 2008, source="tvdb")
    p1 = _pv("e1", "Breaking.Bad.S01E01.mkv", [c])
    p2 = _pv("e2", "Breaking.Bad.S01E02.mkv", [c])
    client, service, _ = make_client([p1, p2])

    client.post(
        "/import/item/e1/choose",
        data={"candidate_id": "81189", "source": "tvdb", "title": "Breaking Bad"},
    )
    assert sorted(service.validated_calls) == [("e1", "81189"), ("e2", "81189")]


def test_ignorer_retire_le_fichier(make_client):
    p1 = _pv("p1", "Alpha.2020.mkv", [_cand("1", "Alpha", 2020)])
    client, service, _ = make_client([p1])
    resp = client.post("/import/item/p1/ignore")
    assert p1.validation_status == ValidationStatus.REJECTED
    assert "Alpha.2020.mkv" not in resp.text


def test_recherche_dans_l_import_poste_vers_import(make_client):
    p1 = _pv("p1", "Alpha.2020.mkv", [_cand("1", "Alpha", 2020)])
    client, _, _ = make_client([p1])
    from src.web.routes import validation as validation_mod

    client.app.include_router(validation_mod.router)
    html = client.get("/validation/p1/search?q=Alpha&target=import").text
    assert "Résultat manuel" in html
    assert 'hx-post="/import/item/p1/choose"' in html
