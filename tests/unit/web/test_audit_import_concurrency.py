"""Audit M4 : l'écran Import et ses tâches de fond ne se marchent pas dessus."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_import_change import _transfer, _validated
from test_import_item import _cand, _pv

from src.web import app as app_module
from src.web.routes import import_ as import_mod
from src.web.routes.transfer import (
    TransferProgress,
    _run_web_transfer,
    ensure_batch_fresh,
    stop_transfer,
)
from src.web.routes.workflow import router as workflow_router
from src.web.season_split import SplitProgress


def _ready():
    ready = _validated("r1", "Anora.2024.mkv", _cand("5", "Anora", 2024))
    return ready, [_transfer(ready, "Anora", 2024, "Films/A/Anora (2024).mkv")]


@pytest.fixture
def store(make_client, monkeypatch):
    """Client avec un fichier prêt ; ``ran`` se remplit si un rangement part."""
    ready, batch = _ready()
    arbitrate = _pv("a1", "Inconnu.2020.mkv", [_cand("1", "Inconnu", 2020)])
    client, service, _ = make_client([ready, arbitrate])
    client.app.include_router(workflow_router)
    client.app.state.transfer_batch = batch
    ran = []

    async def fake_run(container, transfers, progress, *, dry_run=False):
        ran.append(True)
        progress.complete = True

    monkeypatch.setattr(import_mod, "_run_web_transfer", fake_run)
    return client, service, ran


def test_un_lot_perime_n_est_pas_range(store, monkeypatch):
    client, _, ran = store
    unfinished = SimpleNamespace(done=lambda: False)
    monkeypatch.setattr(import_mod, "ensure_batch_fresh", lambda *a: unfinished)
    response = client.post("/import/store")
    assert not ran
    assert "en préparation" in response.text


def test_pas_de_rangement_pendant_la_lecture_d_un_generique(store):
    client, _, ran = store
    client.app.state.credits_checks = SimpleNamespace(running=object())
    client.post("/import/store")
    assert not ran


def test_pas_de_nouveau_lot_pendant_une_fusion():
    state = SimpleNamespace(split_progress=SplitProgress("Série", 1))
    assert ensure_batch_fresh(state, MagicMock()) is None


@pytest.mark.parametrize(
    ("url", "data"),
    [
        ("/import/item/a1/choose", {"candidate_id": "1", "source": "tmdb"}),
        ("/import/item/a1/ignore", {}),
        ("/import/item/r1/change", {}),
        ("/import/duplicate", {"title": "Anora", "choice": "keep_new"}),
        ("/workflow/anomalies/accept", {"tvdb_id": 1, "season": 1}),
        ("/workflow/anomalies/trash", {"tvdb_id": 1, "season": 1}),
    ],
)
def test_aucune_modification_pendant_une_fusion(store, url, data):
    client, service, _ = store
    before = {p.id: p.validation_status for p in service.list_validated()}
    client.app.state.split_progress = SplitProgress("Série", 1)
    response = client.post(url, data=data)
    assert response.status_code == 200
    assert "Une fusion est en cours" in response.text
    assert {p.id: p.validation_status for p in service.list_validated()} == before


def test_arbitrage_possible_pendant_un_rangement(store):
    client, service, _ = store
    client.app.state.transfer_progress = TransferProgress()
    response = client.post("/import/item/a1/ignore")
    assert "déjà en cours" not in response.text
    # Mais un fichier prêt, peut-être en train de bouger, ne se change pas
    assert "déjà en cours" in client.post("/import/item/r1/change").text


def test_arret_du_service_finit_le_fichier_et_enregistre(tmp_path, monkeypatch):
    """Le fichier en cours est rangé et sa fiche écrite ; le suivant attend."""
    state = SimpleNamespace(transfer_progress=TransferProgress())
    moved, saved = [], []

    def transfer_file(source, *_args, **_kwargs):
        moved.append(source.name)
        state.transfer_progress.stop_requested = True
        return SimpleNamespace(success=True, conflict=None, error=None)

    monkeypatch.setattr(
        "src.services.transfer_persistence.persist_transfers",
        lambda session, done: saved.extend(done) or (set(), []),
    )
    container = MagicMock()
    container.config.return_value = SimpleNamespace(
        storage_dir=tmp_path, video_dir=tmp_path
    )
    container.transferer_service.return_value = SimpleNamespace(
        check_conflict=lambda *_: None, transfer_file=transfer_file
    )
    transfers = [
        {"source": tmp_path / n, "destination": tmp_path / f"x{n}"} for n in "ab"
    ]

    async def scenario():
        state.transfer_task = asyncio.create_task(
            _run_web_transfer(container, transfers, state.transfer_progress)
        )
        await stop_transfer(state)
        return state.transfer_task.done()

    # stop_transfer pose l'arrêt avant le premier fichier : rien ne bouge
    assert asyncio.run(scenario())
    assert moved == []

    state.transfer_progress = TransferProgress()
    asyncio.run(_run_web_transfer(container, transfers, state.transfer_progress))
    assert moved == ["a"]
    assert [t["source"].name for t in saved] == ["a"]


def test_taches_de_fond_annulees_a_l_arret():
    async def scenario():
        state = SimpleNamespace(
            workflow_task=asyncio.create_task(asyncio.sleep(60)),
            credits_task=asyncio.create_task(asyncio.sleep(60)),
        )
        await app_module._cancel_background_tasks(state)
        return state.workflow_task.cancelled(), state.credits_task.cancelled()

    assert asyncio.run(scenario()) == (True, True)


@pytest.mark.asyncio
async def test_validate_season_repart_de_la_base():
    from src.services.split_apply import validate_season

    stale, fresh = SimpleNamespace(id="1"), SimpleNamespace(id="1", video_file=None)
    source = SimpleNamespace(pending=stale, path=SimpleNamespace(name="e1.mkv"))
    proposal = SimpleNamespace(targets=[SimpleNamespace(episode=1, sources=(source,))])
    service = MagicMock(validate_candidate=AsyncMock())
    repo = MagicMock()
    repo.get_by_id.return_value = fresh
    await validate_season(proposal, {}, "c", service, repo, MagicMock(), MagicMock())
    assert service.validate_candidate.await_args.args[0] is fresh
