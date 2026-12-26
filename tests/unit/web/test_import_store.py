"""Tests : « Ranger les N prêts » ne range que les prêts (écran Import)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_import_change import _dup_match, _transfer, _validated
from test_import_item import _cand, _pv

from src.services.anomaly_detector import ExcessEpisodeGroup
from src.web.routes import import_ as import_mod
from src.web.routes.transfer import TransferProgress
from src.web.routes.workflow import WorkflowProgress


def _scenario():
    ready = _validated("r1", "Anora.2024.mkv", _cand("5", "Anora", 2024))
    dup = _validated("d1", "Heat.1995.mkv", _cand("10", "Heat", 1995))
    arb = _pv("a1", "Inconnu.2020.mkv", [_cand("1", "Inconnu", 2020)])
    batch = [
        _transfer(ready, "Anora", 2024, "Films/Comédie/A/Anora (2024).mkv"),
        _transfer(
            dup,
            "Heat",
            1995,
            "Films/Policier/H/Heat (1995).mkv",
            has_duplicate=True,
            duplicate_match=_dup_match(),
        ),
    ]
    return [ready, dup, arb], batch


def test_ranger_ne_transfere_que_les_prets(make_client, monkeypatch):
    pendings, batch = _scenario()
    client, service, _ = make_client(pendings)
    client.app.state.transfer_batch = batch
    seen = {}

    async def fake_run(container, transfers, progress, *, dry_run=False):
        seen["ids"] = [t["pending"].id for t in transfers]
        progress.transferred = len(transfers)
        progress.complete = True

    monkeypatch.setattr(import_mod, "_run_web_transfer", fake_run)
    stale = []
    monkeypatch.setattr(import_mod, "mark_batch_stale", lambda s: stale.append(True))

    resp = client.post("/import/store")

    assert resp.status_code == 200
    assert seen["ids"] == ["r1"]
    assert stale, "le lot doit être reconstruit après le rangement"
    # Le doublon non tranché et le fichier à arbitrer gardent leur état
    assert batch[1].get("duplicate_resolution") is None
    assert service.get_pending_by_id("a1").validation_status.value == "pending"
    # Progression branchée sur le compte rendu de l'écran Import
    assert 'data-report-url="/import/report"' in resp.text


def test_ranger_sans_pret_ne_lance_rien(make_client, monkeypatch):
    client, _, _ = make_client([])
    called = []

    async def fake_run(*a, **k):
        called.append(True)

    monkeypatch.setattr(import_mod, "_run_web_transfer", fake_run)
    resp = client.post("/import/store")
    assert not called
    assert "Aucun fichier prêt" in resp.text


def test_ranger_refuse_pendant_un_rangement(make_client, monkeypatch):
    pendings, batch = _scenario()
    client, _, _ = make_client(pendings)
    client.app.state.transfer_batch = batch
    client.app.state.transfer_progress = TransferProgress()  # en cours
    called = []

    async def fake_run(*a, **k):
        called.append(True)

    monkeypatch.setattr(import_mod, "_run_web_transfer", fake_run)
    resp = client.post("/import/store")
    assert not called
    assert "déjà en cours" in resp.text


def test_compte_rendu(make_client):
    client, _, _ = make_client([])
    progress = TransferProgress()
    progress.complete = True
    progress.transferred = 2
    progress.transferred_details = [
        {
            "name": "Anora (2024).mkv",
            "storage": "Films/Comédie/A/Anora (2024).mkv",
            "symlink": "",
        },
        {
            "name": "Dune (2024).mkv",
            "storage": "Films/SF/D/Dune (2024).mkv",
            "symlink": "",
        },
    ]
    progress.errors = 1
    progress.error_files = ["Dune (2024).mkv (transféré, fiche non créée : boum)"]
    progress.duplicates_ignored = 1
    progress.duplicate_files = ["Heat (1995).mkv"]
    client.app.state.transfer_progress = progress
    client.app.state.workflow_progress = SimpleNamespace(
        complete=True, scanned=3, incomplete_files=["Killing.S03E01.mkv — Deluge 63 %"]
    )

    html = client.get("/import/report").text

    assert "Anora (2024).mkv" in html
    assert "fiche non créée" in html
    assert "import" in html and "enrich" in html  # conseil de rattrapage
    assert "Heat (1995).mkv" in html
    assert "Killing.S03E01.mkv — Deluge 63 %" in html
    assert 'href="/library"' in html


def test_pas_de_reconstruction_du_lot_pendant_un_rangement():
    from unittest.mock import MagicMock

    from src.web.routes.transfer import ensure_batch_fresh

    state = SimpleNamespace(transfer_batch=None, transfer_progress=TransferProgress())
    assert ensure_batch_fresh(state, MagicMock()) is None


def test_compte_rendu_signale_les_fichiers_restes_en_attente(make_client):
    """Un doublon non tranché n'est pas rangé : le compte rendu doit le dire."""
    pendings, batch = _scenario()
    client, _, _ = make_client(pendings)
    client.app.state.transfer_batch = batch
    progress = TransferProgress()
    progress.complete = True
    client.app.state.transfer_progress = progress

    html = client.get("/import/report").text
    section = html.split("Non rangés, en attente de ton choix · 2")[1].split(
        "</section>"
    )[0]

    assert "Heat (1995)" in section
    assert "Inconnu" in section


# --- Découpage de saison vérifié avant de ranger des épisodes ---


def _store_episode(make_client, monkeypatch, workflow_progress):
    """Clique sur « Ranger » avec un épisode prêt ; (réponse, ids rangés)."""
    episode = _validated("e1", "Defiance.S01E01.mkv", _cand("7", "Defiance", 2013))
    transfer = _transfer(episode, "Defiance", 2013, "Series/D/Defiance - S01E01.mkv")
    transfer["is_series"] = True
    client, _, _ = make_client([episode])
    client.app.state.transfer_batch = [transfer]
    client.app.state.workflow_progress = workflow_progress
    stored = []

    async def fake_run(container, transfers, progress, *, dry_run=False):
        stored.extend(t["pending"].id for t in transfers)
        progress.complete = True

    monkeypatch.setattr(import_mod, "_run_web_transfer", fake_run)
    monkeypatch.setattr(import_mod, "mark_batch_stale", lambda s: None)
    return client.post("/import/store"), stored


def _scan(error=None, groups=()):
    scan = WorkflowProgress()
    scan.complete = True
    scan.error = error
    scan.anomaly_groups = list(groups)
    return scan


@pytest.mark.parametrize("scan", [None, _scan(error="réseau coupé")])
def test_episodes_refuses_sans_scan_depuis_le_demarrage(make_client, monkeypatch, scan):
    """Les anomalies vivent en mémoire : après un redémarrage, elles sont perdues."""
    resp, stored = _store_episode(make_client, monkeypatch, scan)
    assert stored == []
    assert "Rescanner" in resp.text.split('role="status"')[1].split("</div>")[0]


def test_episodes_refuses_tant_que_la_saison_est_un_cas_particulier(
    make_client, monkeypatch
):
    pending = _pv("e1", "Defiance.S01E01.mkv", [_cand("7", "Defiance", 2013)])
    group = ExcessEpisodeGroup(
        tvdb_id=7,
        series_title="Defiance",
        series_year=2013,
        season_number=1,
        tvdb_count=12,
        season_pendings=[pending],
    )
    resp, stored = _store_episode(make_client, monkeypatch, _scan(groups=[group]))
    assert stored == []
    assert "Defiance saison 1" in resp.text.split('role="status"')[1]


def test_episodes_ranges_apres_un_scan_sans_anomalie(make_client, monkeypatch):
    _, stored = _store_episode(make_client, monkeypatch, _scan())
    assert stored == ["e1"]
