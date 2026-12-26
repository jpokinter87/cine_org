"""Tests : lot périmé et reconstruction en arrière-plan (écran Import)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.web.routes import transfer as transfer_mod


def _pending(pid):
    return SimpleNamespace(id=pid, selected_candidate_id="c")


def _container(validated):
    service = MagicMock()
    service.list_validated.return_value = validated
    container = MagicMock()
    container.validation_service.return_value = service
    container.config.return_value = SimpleNamespace(storage_dir="/st", video_dir="/vi")
    return container


@pytest.fixture
def fake_builder(monkeypatch):
    """Remplace build_transfers_batch : un doublon « Heat (1995) » par fichier."""
    import src.adapters.cli.batch_builder as bb

    calls = []
    gate = asyncio.Event()
    gate.set()

    async def _build(
        validated_list,
        container,
        storage_dir,
        video_dir,
        on_progress=None,
        skipped=None,
    ):
        calls.append([p.id for p in validated_list])
        await gate.wait()
        return [
            {"pending": p, "title": "Heat", "year": 1995, "has_duplicate": True}
            for p in validated_list
        ]

    monkeypatch.setattr(bb, "build_transfers_batch", _build)
    return SimpleNamespace(calls=calls, gate=gate)


@pytest.mark.asyncio
async def test_lot_absent_est_construit(fake_builder):
    state = SimpleNamespace()
    task = transfer_mod.ensure_batch_fresh(state, _container([_pending("a")]))
    await task
    assert [t["pending"].id for t in state.transfer_batch] == ["a"]
    assert fake_builder.calls == [["a"]]


@pytest.mark.asyncio
async def test_lot_frais_n_est_pas_reconstruit(fake_builder):
    state = SimpleNamespace(transfer_batch=[], transfer_batch_stale=False)
    assert transfer_mod.ensure_batch_fresh(state, _container([])) is None
    assert fake_builder.calls == []


@pytest.mark.asyncio
async def test_resolutions_de_doublon_conservees(fake_builder):
    old = {
        "pending": _pending("a"),
        "title": "Heat",
        "year": 1995,
        "has_duplicate": True,
        "duplicate_resolution": "keep_new",
    }
    state = SimpleNamespace(transfer_batch=[old])
    transfer_mod.mark_batch_stale(state)

    await transfer_mod.ensure_batch_fresh(
        state, _container([_pending("a"), _pending("b")])
    )

    assert [t.get("duplicate_resolution") for t in state.transfer_batch] == [
        "keep_new",
        "keep_new",
    ]


@pytest.mark.asyncio
async def test_reconstruction_en_cours_pas_relancee(fake_builder):
    fake_builder.gate.clear()
    state = SimpleNamespace()
    container = _container([_pending("a")])
    t1 = transfer_mod.ensure_batch_fresh(state, container)
    await asyncio.sleep(0)
    transfer_mod.mark_batch_stale(state)
    t2 = transfer_mod.ensure_batch_fresh(state, container)
    assert t2 is t1
    fake_builder.gate.set()
    await t1
    assert len(fake_builder.calls) == 1

    # Périmé pendant la reconstruction : l'appel suivant reconstruit.
    t3 = transfer_mod.ensure_batch_fresh(state, container)
    assert t3 is not None and t3 is not t1
    await t3
    assert len(fake_builder.calls) == 2


@pytest.mark.asyncio
async def test_echec_de_preparation_n_est_pas_relance_en_boucle(monkeypatch):
    """Après un échec, pas de nouvel essai tant qu'aucun choix ne périme le lot."""
    import src.adapters.cli.batch_builder as bb

    calls = []

    async def _boom(
        validated_list,
        container,
        storage_dir,
        video_dir,
        on_progress=None,
        skipped=None,
    ):
        calls.append(1)
        raise RuntimeError("API injoignable")

    monkeypatch.setattr(bb, "build_transfers_batch", _boom)
    state = SimpleNamespace()
    container = _container([_pending("a")])

    await transfer_mod.ensure_batch_fresh(state, container)
    assert state.batch_prepare_progress.error == "API injoignable"
    assert transfer_mod.ensure_batch_fresh(state, container) is None
    assert len(calls) == 1

    transfer_mod.mark_batch_stale(state)
    await transfer_mod.ensure_batch_fresh(state, container)
    assert len(calls) == 2
