"""Fixtures partagées des tests de l'écran Import."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from src.core.entities.video import ValidationStatus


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
        return TestClient(app, client=("127.0.0.1", 50000)), service, stale_marks

    return _make
