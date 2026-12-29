"""Tests TDD : séries « À suivre » dans Lectures en cours, enchaînement DuneHD et timeout play 12s."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

import httpx
import respx
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import EpisodeModel, SeriesModel
from src.services import viewer_state
from src.services.player.dunehd_player import DuneHDPlayer
from src.services.player.dunehd_tracker import (
    ActiveDuneSession,
    DuneHDTracker,
    dunehd_tracker,
)
from src.web.app import app
from src.web.routes import home as home_routes
from src.web.routes.library import player as player_routes

DUNE_PROFILE = {
    "name": "DuneHD",
    "type": "dunehd",
    "ip": "192.168.1.4",
    "smb_movies_prefix": "smb://192.168.1.2/Films",
    "smb_series_prefix": "smb://192.168.1.2/Series TV",
}

_XML_V6_NEAR_END = (
    '<?xml version="1.0" ?>'
    "<command_result>"
    '<param name="protocol_version" value="6"/>'
    '<param name="player_state" value="file_playback"/>'
    '<param name="playback_state" value="playing"/>'
    '<param name="playback_speed" value="256"/>'
    '<param name="playback_position" value="2700"/>'
    '<param name="playback_duration" value="2800"/>'
    "</command_result>"
)

_XML_V6_NAVIGATOR = (
    '<?xml version="1.0" ?>'
    "<command_result>"
    '<param name="protocol_version" value="6"/>'
    '<param name="player_state" value="navigator"/>'
    "</command_result>"
)


def _seed_series(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path}/upnext.db")
    SQLModel.metadata.create_all(engine)

    ep_files = []
    for num, title in (
        (1, "Es-tu heureux"),
        (2, "Le voyage d'une vie"),
        (3, "La boîte"),
    ):
        f = tmp_path / "Series TV" / "Dark Matter (2024)" / f"S01E{num:02d}.mkv"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"fake")
        ep_files.append((num, title, str(f)))

    with Session(engine) as s:
        ser = SeriesModel(title="Dark Matter", year=2024)
        s.add(ser)
        s.commit()
        s.refresh(ser)
        eps = []
        for num, title, fpath in ep_files:
            ep = EpisodeModel(
                series_id=ser.id,
                season_number=1,
                episode_number=num,
                title=title,
                file_path=fpath,
                duration_seconds=2800,
            )
            s.add(ep)
            eps.append(ep)
        s.commit()
        for ep in eps:
            s.refresh(ep)
        return engine, ser.id, [ep.id for ep in eps]


def test_up_next_series_appears_in_resume_shelf_and_can_be_dismissed(
    tmp_path: Path, monkeypatch
):
    """Une série dont S01E01 est vu à 100 % apparaît dans Lectures en cours avec Lancer S01E02."""
    engine, series_id, ep_ids = _seed_series(tmp_path)

    @contextmanager
    def _fake_scope(*_args, **_kwargs):
        with Session(engine) as s:
            yield s

    monkeypatch.setattr(home_routes, "session_scope", _fake_scope)
    monkeypatch.setattr(player_routes, "session_scope", _fake_scope)
    monkeypatch.setattr(database, "_engine", engine)

    # JP termine S01E01 (>= 90 % -> watched=True, position_seconds=0)
    with Session(engine) as s:
        viewer_state.save_playback_position(
            s, "JP", "episode", ep_ids[0], position_seconds=2700, duration_seconds=2800
        )

    client = TestClient(app)
    resp = client.get("/home-shelf?shelf=resume")
    assert resp.status_code == 200
    assert "Dark Matter" in resp.text
    assert "Lancer S01E02" in resp.text
    assert "1/3 · S01E02" in resp.text
    assert f"/library/episodes/{ep_ids[1]}/play?resume=0" in resp.text

    # Masquer la série via la croix × (POST /library/playback/clear entity_type=series)
    clear_resp = client.post(
        "/library/playback/clear",
        data={"entity_type": "series", "entity_id": str(series_id)},
    )
    assert clear_resp.status_code == 200
    assert clear_resp.headers.get("HX-Trigger") == "playbackEnded"

    # Elle n'apparaît plus dans Lectures en cours, mais S01E01 reste bien Vu
    resp_after = client.get("/home-shelf?shelf=resume")
    assert "Dark Matter" not in resp_after.text
    with Session(engine) as s:
        assert viewer_state.get_state(s, "JP", "episode", ep_ids[0]).watched is True

    # Si JP regarde S01E02 plus tard, Dark Matter réapparaît avec Lancer S01E03
    with Session(engine) as s:
        st2 = viewer_state.save_playback_position(
            s, "JP", "episode", ep_ids[1], position_seconds=2750, duration_seconds=2800
        )
        # S'assurer que le timestamp est strictement postérieur au masquage (précision ms)
        st2.last_played_at = st2.last_played_at + timedelta(seconds=2)
        s.add(st2)
        s.commit()

    resp_reappeared = client.get("/home-shelf?shelf=resume")
    assert "Dark Matter" in resp_reappeared.text
    assert "Lancer S01E03" in resp_reappeared.text


def test_up_next_excluded_when_episode_paused_or_series_completed(tmp_path: Path):
    """Pas de doublon si un épisode est en pause, et absent si toute la série est vue."""
    engine, series_id, ep_ids = _seed_series(tmp_path)
    with Session(engine) as s:
        viewer_state.save_playback_position(
            s, "JP", "episode", ep_ids[0], position_seconds=2700, duration_seconds=2800
        )
        # S01E02 en pause à 600s -> exclude_series_ids={series_id} évite le doublon
        viewer_state.save_playback_position(
            s, "JP", "episode", ep_ids[1], position_seconds=600, duration_seconds=2800
        )
        assert (
            viewer_state.list_up_next_series(s, "JP", exclude_series_ids={series_id})
            == []
        )

        # Tout marquer vu -> plus d'épisode suivant
        viewer_state.toggle_watched(s, "JP", "series", series_id)
        assert viewer_state.list_up_next_series(s, "JP") == []


@respx.mock
def test_dunehd_tracker_offers_next_episode_banner_and_chains_next(
    tmp_path: Path, monkeypatch
):
    """Fin naturelle de S01E01 sur DuneHD -> bandeau Lancer S01E02 -> clic enchaîne sur S01E02."""
    engine, _series_id, ep_ids = _seed_series(tmp_path)
    monkeypatch.setattr(database, "_engine", engine)

    @contextmanager
    def _fake_scope(*_args, **_kwargs):
        with Session(engine) as s:
            yield s

    from src.web.routes import remote as remote_routes

    monkeypatch.setattr(remote_routes, "session_scope", _fake_scope)

    # Mapper tmp_path/Series TV → smb://192.168.1.2/Series TV (via /Series/)
    profile = {
        **DUNE_PROFILE,
        "smb_series_prefix": "smb://192.168.1.2/Series TV",
    }
    # Renommer chemin pour contenir /Series/ afin que map_to_smb le reconnaisse
    with Session(engine) as s:
        for idx, eid in enumerate(ep_ids, start=1):
            ep = s.get(EpisodeModel, eid)
            new_path = tmp_path / "Series" / "Dark Matter (2024)" / f"S01E{idx:02d}.mkv"
            new_path.parent.mkdir(parents=True, exist_ok=True)
            new_path.write_bytes(b"fake")
            ep.file_path = str(new_path)
            s.add(ep)
        s.commit()

    route = respx.get("http://192.168.1.4/cgi-bin/do").mock(
        side_effect=[
            # 1) poll_once : S01E01 à 96 % (reached_end=True + auto-watched)
            httpx.Response(200, text=_XML_V6_NEAR_END),
            # 2 & 3) poll_once : 2 ticks navigator -> finished_at activé (session conservée)
            httpx.Response(200, text=_XML_V6_NAVIGATOR),
            httpx.Response(200, text=_XML_V6_NAVIGATOR),
            # 4) POST /remote/dunehd/next -> start_file_playback S01E02
            httpx.Response(200, text=_XML_V6_NEAR_END),
        ]
    )

    tracker = DuneHDTracker()
    sess = ActiveDuneSession(
        profile=profile,
        viewer_name="JP",
        entity_type="episode",
        entity_id=ep_ids[0],
        title="Dark Matter — S01E01",
        next_episode_id=ep_ids[1],
        next_episode_code="S01E02",
        next_episode_title="Le voyage d'une vie",
    )
    tracker.set_active_session(sess)

    assert tracker.poll_once() is True
    assert sess.reached_end is True
    assert tracker.poll_once() is True  # 1er idle
    assert tracker.poll_once() is False  # 2e idle -> fin naturelle avec bandeau
    assert tracker.active_session is sess
    assert sess.is_finished_banner_active() is True

    # Brancher cette session sur le singleton web pour tester la barre et /next
    dunehd_tracker.set_active_session(sess)
    try:
        client = TestClient(app, client=("192.168.1.9", 50000))
        bar = client.get("/remote/dunehd/bar")
        assert bar.status_code == 200
        assert "Dark Matter — S01E01 terminé" in bar.text
        assert (
            "Lancer S01E02 — Le voyage d&#39;une vie" in bar.text
            or "Lancer S01E02 — Le voyage d'une vie" in bar.text
        )
        assert "/remote/dunehd/next" in bar.text
        assert "/remote/dunehd/dismiss" in bar.text

        # Cliquer sur « Lancer S01E02 » enchaîne directement vers S01E02 (avec suivant = S01E03)
        nxt = client.post("/remote/dunehd/next")
        assert nxt.status_code == 200
        assert nxt.headers.get("HX-Trigger") == "playbackEnded"
        assert "Dark Matter — S01E02" in nxt.text
        assert "S01E03 ⏭" in nxt.text
        assert dunehd_tracker.active_session is not None
        assert dunehd_tracker.active_session.entity_id == ep_ids[1]
        assert dunehd_tracker.active_session.next_episode_id == ep_ids[2]
        assert "S01E02.mkv" in route.calls[-1].request.url.params["media_url"]

        # Cliquer sur « Fermer » nettoie la session
        dis = client.post("/remote/dunehd/dismiss")
        assert dis.status_code == 200
        assert dis.text.strip() == ""
        assert dunehd_tracker.active_session is None
    finally:
        dunehd_tracker.set_active_session(None)


def test_dunehd_play_uses_extended_12s_timeout(monkeypatch):
    """start_file_playback utilise un timeout de 12s (réveil veille 4K), status reste à 5s."""
    seen_timeouts: list[tuple[str, float]] = []

    def _fake_get(url, params=None, timeout=None):
        seen_timeouts.append((params["cmd"], timeout))
        return httpx.Response(200, text=_XML_V6_NEAR_END)

    monkeypatch.setattr(httpx, "get", _fake_get)
    player = DuneHDPlayer(DUNE_PROFILE, timeout=5.0)
    player.play(Path("/storage/Films/Action/Test.mkv"))
    player.get_status()

    assert seen_timeouts == [
        ("start_file_playback", 12.0),
        ("status", 5.0),
    ]
