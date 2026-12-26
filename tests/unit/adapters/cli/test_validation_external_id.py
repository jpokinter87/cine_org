"""Tests : option « ID externe » de la validation dans le terminal.

Vont jusqu'à validate_candidate : le candidat retourné doit porter une source
et un ID que la validation sait relire, et un épisode n'accepte qu'une série.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.adapters.cli.validation.interactive_loop import validation_loop
from src.core.entities.video import PendingValidation, VideoFile
from src.core.ports.api_clients import MediaDetails
from src.services.validation import ValidationService

SERIE = MediaDetails(id="245078", title="Deep", year=2026, is_tv=True)
FILM = MediaDetails(id="19995", title="Avatar", year=2009)
SERIE_TVDB = MediaDetails(id="478436", title="Deep", year=2026)

EPISODE = "Deep.S01E02.1080p.mkv"
MOVIE = "Avatar.2009.1080p.mkv"


@pytest.fixture
def service():
    tmdb = MagicMock(_api_key="cle")
    tmdb.get_details = AsyncMock(return_value=FILM)
    tmdb.get_tv_details = AsyncMock(return_value=SERIE)
    tmdb.find_by_imdb_id = AsyncMock(return_value=FILM)
    tvdb = MagicMock(_api_key="cle")
    tvdb.get_details = AsyncMock(return_value=SERIE_TVDB)
    return ValidationService(
        pending_repo=MagicMock(),
        matcher=MagicMock(),
        tmdb_client=tmdb,
        tvdb_client=tvdb,
    )


async def _saisir(service, filename, *saisies):
    """Joue l'option « i » avec les saisies données, puis quitte."""
    pending = PendingValidation(
        id="pv",
        video_file=VideoFile(id="vf", path=Path("/dl") / filename, filename=filename),
        candidates=[],
    )
    base = "src.adapters.cli.validation.interactive_loop"
    with (
        patch(f"{base}.Prompt.ask", side_effect=["i", *saisies, "q"]),
        patch(f"{base}.Confirm.ask", return_value=True),
    ):
        return pending, await validation_loop(pending, service)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "saisies", "attendu"),
    [
        (EPISODE, ("245078", "tmdb"), ("245078", "tmdb_tv", "Deep")),
        (EPISODE, ("478436", "tvdb"), ("478436", "tvdb", "Deep")),
        (MOVIE, ("19995", "tmdb"), ("19995", "tmdb", "Avatar")),
        (MOVIE, ("tt0499549",), ("19995", "tmdb", "Avatar")),
    ],
)
async def test_candidat_retenu_puis_valide(service, filename, saisies, attendu):
    pending, candidat = await _saisir(service, filename, *saisies)

    assert (candidat.id, candidat.source, candidat.title) == attendu
    details = await service.validate_candidate(pending, candidat)
    assert details.title == attendu[2]


@pytest.mark.asyncio
async def test_episode_id_imdb_d_une_serie(service):
    service._tmdb_client.find_by_imdb_id = AsyncMock(return_value=SERIE)

    pending, candidat = await _saisir(service, EPISODE, "tt33093141")

    assert (candidat.id, candidat.source) == ("245078", "tmdb_tv")
    assert (await service.validate_candidate(pending, candidat)) is SERIE


@pytest.mark.asyncio
async def test_episode_id_imdb_d_un_film_refuse(service):
    _, resultat = await _saisir(service, EPISODE, "tt0499549")

    assert resultat == "quit"
