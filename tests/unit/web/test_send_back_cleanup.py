"""Tests : le renvoi en validation retire l'élément du batch préparé.

La préparation n'écrit plus rien en base (fiches créées après le
déplacement, cf. transfer_persistence) : renvoyer un élément ne laisse
donc aucune fiche fantôme (cas « Spider-Noir » associé à tort à « Noire »).
Le renvoi se contente de retirer l'élément, et sa cascade, du batch.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import FastAPI
from starlette.testclient import TestClient


def _make_client(transfers):
    from src.web.routes import transfer as transfer_mod

    pendings = {t["pending"].id: t["pending"] for t in transfers}
    validation_service = MagicMock()
    validation_service.get_pending_by_id.side_effect = lambda pid: pendings.get(pid)
    validation_service.list_validated.return_value = list(pendings.values())

    app = FastAPI()
    app.include_router(transfer_mod.router)
    container = MagicMock()
    container.validation_service.return_value = validation_service
    app.state.container = container
    app.state.transfer_batch = transfers
    return TestClient(app), app


def _transfer(pid: str, candidate_id: str):
    return {
        "pending": SimpleNamespace(id=pid, selected_candidate_id=candidate_id),
        "is_series": False,
    }


def test_send_back_retire_l_element_et_sa_cascade_du_batch():
    transfers = [
        _transfer("p1", "serie"),
        _transfer("p2", "serie"),
        _transfer("p3", "autre"),
    ]
    client, app = _make_client(transfers)

    resp = client.post("/transfer/send-back/p1")

    assert resp.status_code == 200
    assert [t["pending"].id for t in app.state.transfer_batch] == ["p3"]


def test_send_back_without_batch_still_works():
    """Sans batch en mémoire (redémarrage), le renvoi fonctionne."""
    client, app = _make_client([_transfer("p1", "cand")])
    app.state.transfer_batch = None

    resp = client.post("/transfer/send-back/p1")

    assert resp.status_code == 200
