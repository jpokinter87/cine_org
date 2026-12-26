"""Audit M5 : un conflit sans réponse ne laisse pas le flux SSE bloqué."""

import asyncio
from types import SimpleNamespace

from src.web.routes import transfer as transfer_module
from src.web.routes.transfer import TransferProgress, transfer_progress_sse


def _request(progress, disconnected=False):
    async def is_disconnected():
        return disconnected

    app = SimpleNamespace(state=SimpleNamespace(transfer_progress=progress))
    return SimpleNamespace(app=app, is_disconnected=is_disconnected)


async def _read(progress, disconnected=False) -> str:
    response = await transfer_progress_sse(_request(progress, disconnected))
    return "".join([chunk async for chunk in response.body_iterator])


def _pending_conflict() -> TransferProgress:
    progress = TransferProgress()
    progress.conflict_pending = True
    progress.conflict_data = {"type": "name_collision"}
    return progress


def test_conflit_sans_reponse_libere_le_flux(monkeypatch):
    monkeypatch.setattr(transfer_module, "CONFLICT_TIMEOUT", 0.05)

    async def scenario():
        progress = _pending_conflict()

        async def transfer():
            choice = await transfer_module._wait_for_choice(progress, "film.mkv")
            progress.complete = True
            return choice

        task = asyncio.create_task(transfer())
        body = await asyncio.wait_for(_read(progress), 5)
        return await task, body

    choice, body = asyncio.run(scenario())
    assert choice == "skip"
    assert "event: conflict" in body
    assert "event: complete" in body


def test_navigateur_parti_arrete_le_flux():
    async def scenario():
        return await asyncio.wait_for(_read(_pending_conflict(), True), 5)

    assert "event: complete" not in asyncio.run(scenario())
