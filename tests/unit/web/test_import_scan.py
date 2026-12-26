"""Tests : « Rescanner » depuis l'écran Import."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from test_import_item import _cand, _pv

from src.services.season_split import SplitProposal
from src.web.routes import transfer as transfer_mod
from src.web.routes import workflow as workflow_mod
from src.web.routes.workflow import WorkflowProgress


def test_rescanner_lance_le_workflow_et_perime_le_lot(make_client, monkeypatch):
    client, _, _ = make_client([])

    async def fake_workflow(container, filter_type, progress):
        progress.scanned = 4
        progress.complete = True

    monkeypatch.setattr(workflow_mod, "_run_web_workflow", fake_workflow)
    stale = []
    monkeypatch.setattr(workflow_mod, "mark_batch_stale", lambda s: stale.append(True))

    resp = client.post("/import/scan")

    assert resp.status_code == 200
    assert 'data-report-url="/import/overview"' in resp.text
    progress = client.app.state.workflow_progress
    assert progress.complete and progress.finished_at is not None
    assert stale, "fin de scan : le lot doit être reconstruit"


def test_rescanner_refuse_pendant_un_scan(make_client, monkeypatch):
    client, _, _ = make_client([])
    client.app.state.workflow_progress = WorkflowProgress()  # en cours
    called = []

    async def fake_workflow(*a):
        called.append(True)

    monkeypatch.setattr(workflow_mod, "_run_web_workflow", fake_workflow)
    resp = client.post("/import/scan")
    assert not called
    assert "scan est en cours" in resp.text


def test_rescanner_garde_les_choix_sans_confirmation(make_client):
    """Le scan est incrémental : plus rien à perdre, donc plus de confirmation."""
    from datetime import datetime
    from types import SimpleNamespace

    p = _pv("p1", "Alpha.2020.mkv", [_cand("1", "Alpha", 2020)])
    client, _, _ = make_client([p])
    client.app.state.workflow_progress = SimpleNamespace(
        complete=True,
        scanned=3,
        removed=1,
        finished_at=datetime(2026, 12, 14, 21, 5),
        incomplete_files=[],
        anomaly_groups=[],
    )
    html = client.get("/import").text
    assert 'hx-post="/import/scan"' in html
    assert "hx-confirm" not in html.split('hx-post="/import/scan"')[1].split(">")[0]
    assert "Scan de 21:05 · 3 nouveaux · 1 retiré" in html


def test_vue_d_ensemble_montre_cas_particuliers_et_motifs(make_client):
    client, _, _ = make_client([])
    group = SimpleNamespace(
        tvdb_id=1,
        series_title="The Big C",
        series_year=2010,
        season_number=4,
        tvdb_count=4,
        pendings=[object(), object()],
        episode_numbers=[5, 6],
        validated_seasons_count=3,
        can_merge=False,
        split=SplitProposal(),
    )
    progress = WorkflowProgress()
    progress.complete = True
    progress.anomaly_groups = [group]
    progress.incomplete_files = ["Killing.S03E01.mkv — Deluge 63 %"]
    client.app.state.workflow_progress = progress

    html = client.get("/import/overview").text

    assert "Cas particuliers" in html
    assert "The Big C" in html
    assert 'hx-post="/workflow/anomalies/accept"' in html
    assert "Killing.S03E01.mkv — Deluge 63 %" in html


def test_pas_de_preparation_ni_de_rangement_pendant_un_scan(make_client):
    state = SimpleNamespace(transfer_batch=None, workflow_progress=WorkflowProgress())
    assert transfer_mod.ensure_batch_fresh(state, MagicMock()) is None

    client, _, _ = make_client([])
    client.app.state.workflow_progress = WorkflowProgress()
    assert "scan est en cours" in client.post("/import/store").text
