"""Tests de la page /import (coquille : colonne, vue d'ensemble, barre du bas)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import FastAPI
from starlette.testclient import TestClient

from src.core.entities.video import PendingValidation, ValidationStatus, VideoFile

STORAGE = Path("/st")


def _pv(pid, filename, title, year, status, source="tmdb", score=90.0):
    cand = {
        "id": f"c-{pid}",
        "title": title,
        "year": year,
        "source": source,
        "score": score,
    }
    return PendingValidation(
        id=pid,
        video_file=VideoFile(id=pid, path=Path(f"/dl/{filename}"), filename=filename),
        candidates=[cand],
        validation_status=status,
        selected_candidate_id=cand["id"]
        if status == ValidationStatus.VALIDATED
        else None,
    )


def _transfer(p, title, year, rel, **extra):
    return {
        "pending": p,
        "source": p.video_file.path,
        "destination": STORAGE / rel,
        "new_filename": Path(rel).name,
        "is_series": False,
        "title": title,
        "year": year,
        **extra,
    }


def _client(pendings=(), validated=(), batch=None, incomplete=()):
    from src.web.routes import import_ as import_mod

    service = MagicMock()
    service.list_pending.return_value = list(pendings)
    service.list_validated.return_value = list(validated)
    container = MagicMock()
    container.validation_service.return_value = service
    container.config.return_value = SimpleNamespace(
        storage_dir=STORAGE, video_dir=Path("/vi")
    )

    app = FastAPI()
    app.include_router(import_mod.router)
    app.state.container = container
    app.state.transfer_batch = batch
    app.state.transfer_batch_stale = False
    app.state.workflow_progress = SimpleNamespace(
        complete=True, scanned=7, incomplete_files=list(incomplete)
    )
    return TestClient(app, client=("127.0.0.1", 50000))


def _scenario():
    arb = _pv(
        "p1",
        "Le.Proces.2024.FRENCH.1080p.mkv",
        "Le Procès",
        2024,
        ValidationStatus.PENDING,
        score=61.0,
    )
    dup = _pv("v1", "Heat.1995.mkv", "Heat", 1995, ValidationStatus.VALIDATED)
    ready = _pv(
        "v2", "Anora.2024.mkv", "Anora", 2024, ValidationStatus.VALIDATED, score=91.0
    )
    batch = [
        _transfer(
            dup, "Heat", 1995, "Films/Policier/H/Heat (1995).mkv", has_duplicate=True
        ),
        _transfer(ready, "Anora", 2024, "Films/Comédie/A/Anora (2024).mkv"),
    ]
    return [arb], [dup, ready], batch


def test_page_affiche_chaque_statut():
    pendings, validated, batch = _scenario()
    resp = _client(
        pendings, validated, batch, ["Killing.S03E01.mkv — Deluge 63 %"]
    ).get("/import")
    assert resp.status_code == 200
    html = resp.text
    assert "Le.Proces.2024.FRENCH.1080p.mkv" in html
    assert "Heat (1995)" in html
    assert "Anora (2024)" in html
    assert "Films/Comédie/A" in html
    assert "Killing.S03E01.mkv — Deluge 63 %" in html
    for css in ("dot-arbitrate", "dot-duplicate", "dot-ready"):
        assert css in html


def test_barre_du_bas_compte_les_prets_et_les_attentes():
    pendings, validated, batch = _scenario()
    html = _client(pendings, validated, batch).get("/import").text
    assert "1 prêt sera rangé" in html
    assert "1 à arbitrer et 1 doublon restent en attente" in html
    assert "Ranger le prêt" in html


def test_bouton_ranger_desactive_sans_pret():
    pendings, _, _ = _scenario()
    html = _client(pendings).get("/import").text
    assert 'id="import-store-btn" disabled' in html


def test_lot_en_preparation_se_rafraichit():
    _, validated, _ = _scenario()
    client = _client(validated=validated, batch=[])
    client.app.state.transfer_batch_stale = True  # reconstruction à venir
    html = client.get("/import/overview").text
    assert "en préparation" in html.lower()
    assert 'hx-trigger="every 1s"' in html


def test_filtre_limite_la_colonne():
    pendings, validated, batch = _scenario()
    html = _client(pendings, validated, batch).get("/import/sidebar?filter=ready").text
    assert "Anora (2024)" in html
    assert "Le.Proces.2024.FRENCH.1080p.mkv" not in html


def test_ecran_vide():
    html = _client().get("/import").text
    assert "Rien à importer" in html


def test_echec_de_preparation_affiche_et_arrete_le_sondage():
    """Un lot en échec : message visible, plus de rafraîchissement chaque seconde."""
    ok = _pv(
        "p9", "Heat.1995.mkv", "Heat", 1995, ValidationStatus.VALIDATED, score=99.0
    )
    client = _client(validated=[ok], batch=[])
    client.app.state.batch_prepare_progress = SimpleNamespace(
        complete=True, error="API injoignable"
    )
    html = client.get("/import/overview").text
    assert "La préparation a échoué" in html
    assert "API injoignable" in html
    assert 'hx-trigger="every 1s"' not in html
