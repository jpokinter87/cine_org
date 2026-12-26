"""Audit m3, m6, m7, m8, m9 et I3 : cas limites web et API."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine

from src.adapters.api.tvdb_client import TVDBClient
from src.core.ports.api_clients import SearchResult
from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import MovieModel, MovieVersionModel
from src.web.credits_check import CreditsCheck, CreditsChecks, run_check
from src.web.deps import is_master_request
from src.web.import_state import ImportGroup, ImportItem
from src.web.routes.library.helpers import _matched_french_aliases
from src.web.routes.library.player import _playing_html
from src.web.routes.transfer import send_back_pending
from src.web.routes.validation import _is_series


@pytest.fixture
def client(tmp_path, monkeypatch):
    from src.web.app import app

    engine = create_engine(
        f"sqlite:///{tmp_path}/t.db", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    with Session(engine) as session:
        for title in ("Amélie", "100% cachemire", "Alien"):
            session.add(MovieModel(title=title, codec_audio="DD+", year=2001))
        session.commit()
    return TestClient(app, client=("127.0.0.1", 50000))


# ── m3 ──


@pytest.mark.parametrize("url", ["/import/duplicate", "/transfer/resolve-conflict"])
def test_choix_inconnu_refuse(client, url):
    data = {"title": "X", "choice": "tout effacer"}
    assert client.post(url, data=data).status_code == 422


# ── m6 ──


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Dark.S1E01.mkv", True),
        ("One.Piece.S01E100.mkv", True),
        ("Dark.1x01.mkv", True),
        ("Dark_S01E01_1080p.mkv", True),
        ("Dark_1x01.mkv", True),
        ("Alien_1920x1080.mkv", False),
        ("Alien.1920x1080.x264.mkv", False),
        ("Alien.1979.mkv", False),
    ],
)
def test_reconnaissance_d_un_episode(name, expected):
    assert _is_series([], name) is expected


@pytest.mark.asyncio
@respx.mock
async def test_jeton_refuse_renouvele_une_seule_fois(monkeypatch):
    from unittest.mock import AsyncMock

    base = "https://api4.thetvdb.com/v4"
    tokens = iter(["ancien", "neuf", "de trop"])
    login = respx.post(f"{base}/login").mock(
        side_effect=lambda _: httpx.Response(
            200, json={"data": {"token": next(tokens)}}
        )
    )

    def _answer(request):
        fresh = request.headers["Authorization"] == "Bearer neuf"
        return httpx.Response(200 if fresh else 401, json={"data": {}})

    respx.get(url__startswith=f"{base}/series/").mock(side_effect=_answer)
    tvdb = TVDBClient("cle", AsyncMock())
    await tvdb._ensure_token()
    await asyncio.gather(*(tvdb._get_json(f"/series/{n}") for n in range(4)))
    assert login.call_count == 2


# ── m7 ──


def test_bouton_restaure_pour_une_serie():
    assert "entity_type=series" in _playing_html(1, "series", 4)
    assert "entity_type=movies" in _playing_html(1, "inconnu", 4)


def test_une_version_ne_compte_qu_une_fois(client):
    with Session(database._engine) as session:
        for _ in range(2):
            session.add(MovieVersionModel(movie_id=1, file_path="/s/a.mkv"))
        with pytest.raises(IntegrityError):
            session.commit()


# ── m8, m9 ──


def test_pourcent_cherche_comme_un_caractere(client):
    html = client.get("/library/", params={"q": "100%"}).text
    assert "100% cachemire" in html
    assert "Alien" not in html


def test_espaces_seuls_ne_filtrent_pas(client):
    assert "Alien" in client.get("/library/", params={"q": "   "}).text


def test_codec_encode_dans_les_liens(client):
    assert "codec_audio=DD%2B" in client.get("/library/movies/1").text
    html = client.get("/library/", params={"codec_audio": "DD+", "q": "Alien"}).text
    assert "Alien" in html
    assert "codec_audio=DD+" not in html


@pytest.mark.parametrize(
    ("host", "expected"),
    [("::ffff:127.0.0.1", True), ("::ffff:192.168.1.42", False)],
)
def test_adresse_ipv4_vue_en_ipv6(host, expected):
    request = SimpleNamespace(
        client=SimpleNamespace(host=host), scope={"server": ("192.168.1.15", 8000)}
    )
    assert is_master_request(request) is expected


# ── m10 ──


def test_renvoi_en_arbitrage_limite_a_la_meme_source():
    def _entry(id_, source):
        candidate = SearchResult(id="7", title="X", source=source)
        return SimpleNamespace(
            id=id_, selected_candidate_id="7", candidates=[candidate]
        )

    entries = [_entry("a", "tmdb"), _entry("b", "tmdb"), _entry("c", "tvdb")]
    service = SimpleNamespace(
        reset_to_pending=lambda _: None, list_validated=lambda: entries
    )
    state = SimpleNamespace(transfer_batch=None)
    assert send_back_pending(state, service, entries[0]) == {"a", "b"}


# ── I3 ──


def test_libelle_du_nombre_de_fichiers():
    def _group(*names):
        items = [ImportItem(pending_id=n, filename=n, status="ready") for n in names]
        return ImportGroup(label="X", items=items).count_label

    assert _group("X.S01E01.mkv", "X.S01E02.mkv") == "2 ép."
    assert _group("X.Part1.mkv", "X.Part2.mkv") == "2 fichiers"


@pytest.mark.asyncio
async def test_resultats_de_generique_oublies_apres_arbitrage(monkeypatch):
    from src.web import credits_check

    async def _verdict(*_, **__):
        return SimpleNamespace()

    monkeypatch.setattr(credits_check, "verify_by_credits", _verdict)
    checks = CreditsChecks(running=CreditsCheck(pending_id="2", keys=()))
    checks.done = {"1": object(), "3": object()}
    pending = SimpleNamespace(
        id="2", candidates=[], video_file=SimpleNamespace(path="/x.mkv")
    )
    service = SimpleNamespace(
        get_credit_names=None, list_pending=lambda: [SimpleNamespace(id="3")]
    )
    await run_check(checks, service, pending, is_series=False)
    assert set(checks.done) == {"2", "3"}


def test_alias_imdb_avec_ligature_et_pourcent(client):
    from sqlalchemy import text

    with Session(database._engine) as session:
        session.exec(
            text(
                "CREATE TABLE IF NOT EXISTS imdb_akas (tconst TEXT, title TEXT, "
                "title_normalized TEXT, region TEXT, language TEXT)"
            )
        )
        session.exec(
            text(
                "INSERT INTO imdb_akas (tconst, title, title_normalized, region) "
                "VALUES ('tt1', 'Le Cœur', 'le cœur', 'FR')"
            )
        )
        session.commit()
        aliases = _matched_french_aliases(session, ["tt1"], "coeur")
        assert aliases == {"tt1": "Le Cœur"}
        assert _matched_french_aliases(session, ["tt1"], "%") == {}
