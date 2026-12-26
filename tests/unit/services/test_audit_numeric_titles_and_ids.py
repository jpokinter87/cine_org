"""Audit M8 : titres purement numériques, année TVDB et recherche par ID."""

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from src.adapters.parsing.guessit_parser import GuessitFilenameParser
from src.core.ports.api_clients import MediaDetails, SearchResult
from src.services.matcher import MatcherService
from src.services.validation import ValidationService
from src.services.workflow.pending_factory import _search_and_score_series
from src.utils.helpers import filename_title
from src.web.routes.validation import lookup_external_id


@pytest.mark.parametrize(
    ("filename", "title"),
    [
        ("1984.mkv", "1984"),
        ("1923.S01E01.mkv", "1923"),
        ("1917.2019.1080p.mkv", "1917"),
        ("Dune.2021.mkv", "Dune"),
    ],
)
def test_titre_numerique(filename, title):
    assert filename_title(filename) == title
    assert GuessitFilenameParser().parse(filename).title == title


def test_le_nombre_pris_pour_titre_n_est_pas_l_annee():
    assert GuessitFilenameParser().parse("1923.S01E01.mkv").year is None
    assert GuessitFilenameParser().parse("1917.2019.1080p.mkv").year == 2019


@pytest.mark.asyncio
async def test_serie_d_une_autre_annee_proposee_mais_jamais_validee_seule():
    """« Yellowstone.1923 » : Yellowstone (2018) est proposée, pas retenue d'office."""
    found = [SearchResult(id="1", title="Yellowstone", year=2018, source="tvdb")]

    async def search(query, year=None):
        return [] if year else found

    tvdb = MagicMock(_api_key="k", search=AsyncMock(side_effect=search))
    tvdb.get_details = AsyncMock(return_value=None)
    result = await _search_and_score_series("Yellowstone", 1923, MatcherService(), tvdb)
    assert [c.id for c in result] == ["1"]
    assert not ValidationService(MagicMock(), MagicMock()).should_auto_validate(result)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("id_type", "value"),
    [("tmdb", "../account"), ("tvdb", "12?x=1"), ("imdb", "tt12"), ("tmdb", "")],
)
async def test_id_malforme_n_atteint_pas_l_api(id_type, value):
    tmdb, tvdb = MagicMock(_api_key="k"), MagicMock(_api_key="k")
    service = ValidationService(MagicMock(), MagicMock(), tmdb, tvdb)
    assert await service.search_by_external_id(id_type, value) is None
    assert not tmdb.method_calls and not tvdb.method_calls


@pytest.mark.asyncio
async def test_api_en_panne_donne_un_message():
    service = MagicMock()
    service.search_by_external_id = AsyncMock(side_effect=httpx.ConnectError("x"))
    details, problem = await lookup_external_id(service, "tmdb", " 603 ")
    assert details is None
    assert "ne répond pas" in problem


@pytest.mark.asyncio
async def test_saisie_nettoyee():
    service = MagicMock()
    service.search_by_external_id = AsyncMock(
        return_value=MediaDetails(id="603", title="Matrix")
    )
    await lookup_external_id(service, "imdb", " 0133093 ")
    service.search_by_external_id.assert_awaited_once_with(
        "imdb", "tt0133093", is_series=False
    )


def test_titre_lu_avec_le_codec_av1():
    from src.utils.helpers import filename_title

    name = "Spider-Noir.S01E01.MULTi.1080p.AV1-jaaj.mkv"
    assert filename_title(name) == "Spider-Noir"
