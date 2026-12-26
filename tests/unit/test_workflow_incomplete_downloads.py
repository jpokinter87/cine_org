"""Les téléchargements inachevés écartés au scan remontent dans les résultats web."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.web.deps import templates
from src.web.routes.workflow import WorkflowProgress, _run_web_workflow


@pytest.mark.asyncio
async def test_incomplete_files_reach_progress():
    scanner = MagicMock()
    scanner.scan_downloads.return_value = iter([])
    scanner.scan_undersized_files.return_value = iter([])
    scanner.incomplete_files = [(Path("/dl/Séries/Show.S01E01.mkv"), "Deluge : 63 %")]
    container = MagicMock()
    container.scanner_service.return_value = scanner
    service = container.validation_service.return_value
    service.list_pending.return_value = []
    service.list_validated.return_value = []
    service.collect_ambiguous_ids.return_value = set()
    service.collect_season_remap_ids = AsyncMock(return_value={})

    progress = WorkflowProgress()
    await _run_web_workflow(container, "all", progress)

    assert progress.complete
    assert progress.error is None
    assert progress.incomplete_files == ["Show.S01E01.mkv — Deluge : 63 %"]


def test_import_sidebar_lists_incomplete_files():
    """La colonne de l'écran Import liste les téléchargements inachevés du scan."""
    from pathlib import Path

    from src.web.import_state import build_import_view

    progress = WorkflowProgress()
    progress.complete = True
    progress.incomplete_files = ["Show.S01E01.mkv — Deluge : 63 %"]
    view = build_import_view([], [], None, progress.incomplete_files, Path("/st"))

    html = templates.get_template("import/_sidebar.html").render(
        view=view, counts=view.counts, active_filter="all", last_scan=progress
    )

    assert "En cours de téléchargement" in html
    assert "Show.S01E01.mkv — Deluge : 63 %" in html


@pytest.mark.asyncio
async def test_cli_scan_step_prints_incomplete_files():
    from rich.console import Console

    from src.services.workflow.dataclasses import WorkflowConfig, WorkflowState
    from src.services.workflow.scan_step import ScanStepMixin

    class _Step(ScanStepMixin):
        async def _handle_undersized_files(self, config, state):
            return None

    step = _Step()
    step._console = Console(record=True, width=200)
    step._scanner = MagicMock()
    step._scanner.scan_downloads.return_value = iter([])
    step._scanner.incomplete_files = [
        (Path("/dl/Films/Film.2024.mkv"), "41 % de blocs vides")
    ]

    await step._scan_downloads(WorkflowConfig(), WorkflowState())

    out = step._console.export_text()
    assert "1 fichier(s) en cours de téléchargement" in out
    assert "Film.2024.mkv — 41 % de blocs vides" in out
