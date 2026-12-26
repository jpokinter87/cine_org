"""Tests : option « a » (générique) de la validation dans le terminal."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.adapters.cli.validation.interactive_loop import validation_loop
from src.core.entities.video import PendingValidation, VideoFile
from src.core.ports.api_clients import SearchResult
from src.services.credits_analyzer import CreditsCandidate, decide

BASE = "src.adapters.cli.validation.interactive_loop"
NAMES = ("Mireille Enos", "Joel Kinnaman")
CANDIDATES = [
    SearchResult(id="1", title="The Killing", year=2007, score=80, source="tmdb"),
    SearchResult(id="2", title="The Killing", year=2011, score=100, source="tmdb"),
]


async def _run(lines, confirm=True, missing=""):
    """Joue l'option « a » avec le texte de générique donné, puis quitte."""
    path = Path("/dl/The.Killing.mkv")
    pending = PendingValidation(
        id="pv",
        video_file=VideoFile(id="vf", path=path, filename=path.name),
        candidates=CANDIDATES,
    )
    verdict = decide(
        [CreditsCandidate(CANDIDATES[0]), CreditsCandidate(CANDIDATES[1], NAMES)],
        lines,
    )
    service = MagicMock()
    service._get_details_from_source = AsyncMock(return_value=None)
    service.validate_candidate = AsyncMock()
    with (
        patch(f"{BASE}.Prompt.ask", side_effect=["a", "q"]),
        patch(f"{BASE}.Confirm.ask", return_value=confirm) as ask,
        patch(f"{BASE}.missing_prerequisites", return_value=missing),
        patch(f"{BASE}.verify_by_credits", AsyncMock(return_value=verdict)) as verify,
    ):
        result = await validation_loop(pending, service)
    service.validate_candidate.assert_not_called()
    return result, ask, verify


@pytest.mark.asyncio
async def test_confirmed_recommendation_is_returned():
    result, ask, _ = await _run(NAMES)
    assert result.id == "2"
    ask.assert_called_once()


@pytest.mark.asyncio
async def test_refused_recommendation_validates_nothing():
    result, _, _ = await _run(NAMES, confirm=False)
    assert result == "quit"


@pytest.mark.asyncio
async def test_no_conclusion_asks_nothing(capsys):
    result, ask, _ = await _run(NAMES[:1])
    assert result == "quit"
    ask.assert_not_called()
    output = capsys.readouterr().out
    assert "Pas de conclusion" in output
    assert "casting indisponible" in output


@pytest.mark.asyncio
async def test_missing_tool_is_explained(capsys):
    result, _, verify = await _run(NAMES, missing="Tesseract est absent (sudo apt…)")
    assert result == "quit"
    verify.assert_not_called()
    assert "Tesseract est absent" in capsys.readouterr().out
