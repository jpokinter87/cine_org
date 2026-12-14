"""Tests de l'arbitrage en place dans l'écran Import (/import/item/...)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from src.core.entities.video import PendingValidation, ValidationStatus, VideoFile


class FakeValidationService:
    """Service de validation en mémoire : les statuts évoluent vraiment."""

    def __init__(self, pendings):
        self.items = {p.id: p for p in pendings}
        self.validated_calls: list[tuple[str, str]] = []

    def _by(self, status):
        return [p for p in self.items.values() if p.validation_status == status]

    def list_pending(self):
        return self._by(ValidationStatus.PENDING)

    def list_validated(self):
        return self._by(ValidationStatus.VALIDATED)

    def list_auto_validated(self):
        return []

    def get_pending_by_id(self, pid):
        return self.items.get(pid)

    async def validate_candidate(self, pending, candidate):
        pending.validation_status = ValidationStatus.VALIDATED
        pending.selected_candidate_id = candidate.id
        self.validated_calls.append((pending.id, candidate.id))

    def reject_pending(self, pending):
        pending.validation_status = ValidationStatus.REJECTED

    async def search_manual(self, q, is_series=False, year=None):
        from src.core.ports.api_clients import SearchResult

        return [
            SearchResult(id="777", title="Résultat manuel", year=2001, source="tmdb")
        ]


def _pv(pid, filename, cands):
    return PendingValidation(
        id=pid,
        video_file=VideoFile(id=pid, path=Path(f"/dl/{filename}"), filename=filename),
        candidates=cands,
    )


def _cand(cid, title, year, source="tmdb", score=70.0):
    return {"id": cid, "title": title, "year": year, "source": source, "score": score}


@pytest.fixture
def make_client(monkeypatch):
    from src.web.routes import import_ as import_mod

    stale_marks = []
    monkeypatch.setattr(import_mod, "ensure_batch_fresh", lambda state, c: None)
    monkeypatch.setattr(
        import_mod, "mark_batch_stale", lambda state: stale_marks.append(True)
    )

    def _make(pendings):
        service = FakeValidationService(pendings)
        container = MagicMock()
        container.validation_service.return_value = service
        container.config.return_value = SimpleNamespace(
            storage_dir=Path("/st"), video_dir=Path("/vi")
        )
        container.tmdb_client.return_value._api_key = None
        container.tvdb_client.return_value._api_key = None
        container.matcher_service.return_value.score_results.side_effect = (
            lambda results, *a, **k: results
        )
        app = FastAPI()
        app.include_router(import_mod.router)
        app.state.container = container
        app.state.transfer_batch = []
        return TestClient(app), service, stale_marks

    return _make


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
