"""Tests : le renvoi en arbitrage retire l'élément du batch préparé.

La préparation n'écrit plus rien en base (fiches créées après le
déplacement, cf. transfer_persistence) : renvoyer un élément ne laisse
donc aucune fiche fantôme (cas « Spider-Noir » associé à tort à « Noire »).
Le renvoi (« Changer » dans l'écran Import) se contente de retirer
l'élément, et sa cascade, du batch.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from src.web.routes.transfer import send_back_pending


def _service(pendings):
    service = MagicMock()
    service.list_validated.return_value = list(pendings)
    return service


def _transfer(pid: str, candidate_id: str):
    return {
        "pending": SimpleNamespace(
            id=pid, selected_candidate_id=candidate_id, candidates=[]
        ),
        "is_series": False,
    }


def test_send_back_retire_l_element_et_sa_cascade_du_batch():
    transfers = [
        _transfer("p1", "serie"),
        _transfer("p2", "serie"),
        _transfer("p3", "autre"),
    ]
    state = SimpleNamespace(transfer_batch=transfers)
    service = _service([t["pending"] for t in transfers])

    sent = send_back_pending(state, service, transfers[0]["pending"])

    assert sent == {"p1", "p2"}
    assert [t["pending"].id for t in state.transfer_batch] == ["p3"]


def test_send_back_without_batch_still_works():
    """Sans batch en mémoire (redémarrage), le renvoi fonctionne."""
    t = _transfer("p1", "cand")
    state = SimpleNamespace(transfer_batch=None)
    service = _service([t["pending"]])

    assert send_back_pending(state, service, t["pending"]) == {"p1"}
    service.reset_to_pending.assert_called_once_with(t["pending"])
