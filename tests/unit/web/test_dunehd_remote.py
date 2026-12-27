"""Tests unitaires Lot 3 (Étape 3) : télécommande DuneHD mobile et sélecteur spectateur."""

from __future__ import annotations

from pathlib import Path

import httpx
import respx
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import MovieModel
from src.services import viewer_state
from src.services.player.dunehd_tracker import ActiveDuneSession, dunehd_tracker
from src.web.app import app
from src.web.viewer import VIEWER_COOKIE_NAME

DUNE_PROFILE = {
    "name": "DuneHD",
    "type": "dunehd",
    "ip": "192.168.1.4",
    "smb_movies_prefix": "smb://192.168.1.2/Films",
    "smb_series_prefix": "smb://192.168.1.2/Series TV",
}

_XML_STATUS_PLAYING = (
    '<?xml version="1.0"?>'
    "<command_result>"
    '<param name="command_status" value="ok"/>'
    '<param name="player_state" value="file_playback"/>'
    '<param name="playback_state" value="playing"/>'
    '<param name="playback_speed" value="256"/>'
    '<param name="playback_position" value="1234"/>'
    '<param name="playback_duration" value="5400"/>'
    '<param name="playback_volume" value="80"/>'
    '<param name="audio_track" value="0"/>'
    '<param name="audio_track.0.lang" value="fre"/>'
    '<param name="audio_track.0.codec" value="DTS"/>'
    '<param name="audio_track.1.lang" value="eng"/>'
    '<param name="audio_track.1.codec" value="AC3"/>'
    '<param name="subtitles_track" value="0"/>'
    '<param name="subtitles_track.0.lang" value="fre"/>'
    "</command_result>"
)

_XML_STATUS_PAUSED = _XML_STATUS_PLAYING.replace(
    'value="playing"', 'value="paused"'
).replace('value="256"', 'value="0"')

_XML_OK = (
    '<?xml version="1.0"?>'
    "<command_result>"
    '<param name="command_status" value="ok"/>'
    '<param name="player_state" value="file_playback"/>'
    "</command_result>"
)


def _lan_client() -> TestClient:
    """Simule un téléphone Android sur le réseau local (hors machine maître)."""
    return TestClient(app, client=("192.168.1.42", 50000))


def test_remote_bar_empty_when_no_active_session():
    dunehd_tracker.set_active_session(None)
    client = _lan_client()
    resp = client.get("/remote/dunehd/bar")
    assert resp.status_code == 200
    assert resp.text.strip() == ""


@respx.mock
def test_remote_bar_renders_controls_when_playing_from_lan():
    respx.get("http://192.168.1.4/cgi-bin/do").mock(
        return_value=httpx.Response(200, text=_XML_STATUS_PLAYING)
    )
    dunehd_tracker.set_active_session(
        ActiveDuneSession(
            profile=DUNE_PROFILE,
            viewer_name="JP",
            entity_type="movie",
            entity_id=42,
            title="Inception",
        )
    )
    try:
        client = _lan_client()
        resp = client.get("/remote/dunehd/bar")
        assert resp.status_code == 200
        body = resp.text
        assert "Inception" in body
        assert "20:34" in body
        assert "1:30:00" in body
        assert "/remote/dunehd/play-pause" in body
        assert "/remote/dunehd/seek" in body
        assert "/remote/dunehd/stop" in body
        assert "/remote/dunehd/audio" in body
        assert "/remote/dunehd/subtitles" in body
        assert "FRE (DTS)" in body
        assert "ENG (AC3)" in body
        assert "every 5s" in body
    finally:
        dunehd_tracker.set_active_session(None)


@respx.mock
def test_remote_controls_play_pause_seek_audio_subtitles_volume():
    route = respx.get("http://192.168.1.4/cgi-bin/do").mock(
        side_effect=[
            # play-pause -> toggle (status + pause) + bar refresh (status)
            httpx.Response(200, text=_XML_STATUS_PLAYING),
            httpx.Response(200, text=_XML_OK),
            httpx.Response(200, text=_XML_STATUS_PAUSED),
            # seek delta=+30 -> status + set_playback_position + bar refresh
            httpx.Response(200, text=_XML_STATUS_PAUSED),
            httpx.Response(200, text=_XML_OK),
            httpx.Response(200, text=_XML_STATUS_PAUSED),
            # audio track=1 -> set_playback_state + bar refresh
            httpx.Response(200, text=_XML_OK),
            httpx.Response(200, text=_XML_STATUS_PAUSED),
            # subtitles track=0 -> set_playback_state + bar refresh
            httpx.Response(200, text=_XML_OK),
            httpx.Response(200, text=_XML_STATUS_PAUSED),
            # volume level=70 -> set_playback_state + bar refresh
            httpx.Response(200, text=_XML_OK),
            httpx.Response(200, text=_XML_STATUS_PAUSED),
        ]
    )
    dunehd_tracker.set_active_session(
        ActiveDuneSession(
            profile=DUNE_PROFILE,
            viewer_name="JP",
            entity_type="movie",
            entity_id=1,
            title="Dune",
        )
    )
    try:
        client = _lan_client()
        r1 = client.post("/remote/dunehd/play-pause")
        assert r1.status_code == 200
        assert "Reprendre" in r1.text or "Lecture" in r1.text

        r2 = client.post("/remote/dunehd/seek", data={"delta": "30"})
        assert r2.status_code == 200

        r3 = client.post("/remote/dunehd/audio", data={"track": "1"})
        assert r3.status_code == 200

        r4 = client.post("/remote/dunehd/subtitles", data={"track": "0"})
        assert r4.status_code == 200

        r5 = client.post("/remote/dunehd/volume", data={"level": "70"})
        assert r5.status_code == 200

        cmds = [call.request.url.params.get("cmd") for call in route.calls]
        assert "set_playback_state" in cmds
        seek_calls = [
            call.request.url.params
            for call in route.calls
            if call.request.url.params.get("cmd") == "set_playback_state"
            and "position" in call.request.url.params
        ]
        assert len(seek_calls) == 1
        assert seek_calls[0]["position"] == "1264"
    finally:
        dunehd_tracker.set_active_session(None)


@respx.mock
def test_remote_stop_saves_position_before_stopping_dunehd(tmp_path: Path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/remote_stop.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)

    with Session(engine) as s:
        movie = MovieModel(title="Alien", year=1979, duration_seconds=5400)
        s.add(movie)
        s.commit()
        s.refresh(movie)
        movie_id = movie.id

    route = respx.get("http://192.168.1.4/cgi-bin/do").mock(
        side_effect=[
            httpx.Response(
                200, text=_XML_STATUS_PLAYING
            ),  # 1) lecture position avant stop
            httpx.Response(200, text=_XML_OK),  # 2) main_screen (stop)
        ]
    )
    dunehd_tracker.set_active_session(
        ActiveDuneSession(
            profile=DUNE_PROFILE,
            viewer_name="Patricia",
            entity_type="movie",
            entity_id=movie_id,
            title="Alien",
        )
    )
    try:
        client = _lan_client()
        resp = client.post("/remote/dunehd/stop")
        assert resp.status_code == 200
        assert resp.text.strip() == ""
        assert resp.headers.get("HX-Trigger") == "playbackEnded"
        assert dunehd_tracker.active_session is None

        # Vérifier l'ordre exact : status AVANT main_screen
        cmds = [call.request.url.params.get("cmd") for call in route.calls]
        assert cmds == ["status", "main_screen"]

        # Position sauvegardée pour Patricia
        with Session(engine) as s:
            st = viewer_state.get_state(s, "Patricia", "movie", movie_id)
            assert st.position_seconds == 1234
    finally:
        dunehd_tracker.set_active_session(None)


def test_viewer_select_sets_cookie_and_validates_profile(monkeypatch):
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia,Willow")
    client = _lan_client()

    resp = client.post(
        "/viewer/select",
        data={"viewer": "Patricia"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 204
    assert resp.headers.get("HX-Refresh") == "true"
    assert resp.cookies.get(VIEWER_COOKIE_NAME) == "Patricia"

    # Un profil inconnu retombe sur le profil par défaut (JP)
    resp_invalid = client.post(
        "/viewer/select",
        data={"viewer": "Intruder"},
        headers={"HX-Request": "true"},
    )
    assert resp_invalid.status_code == 204
    assert resp_invalid.cookies.get(VIEWER_COOKIE_NAME) == "JP"


# --- Régression firmware Dune HD AV1 4K (protocol_version="6", sans command_status) ---

_XML_V6_STANDBY = (
    '<?xml version="1.0" ?>'
    "<command_result>"
    '<param name="protocol_version" value="6"/>'
    '<param name="player_state" value="standby"/>'
    '<param name="playback_volume" value="80"/>'
    '<param name="product_name" value="AV1 4K"/>'
    "</command_result>"
)

_XML_V6_PLAYING = (
    '<?xml version="1.0" ?>'
    "<command_result>"
    '<param name="protocol_version" value="6"/>'
    '<param name="player_state" value="file_playback"/>'
    '<param name="playback_state" value="playing"/>'
    '<param name="playback_speed" value="256"/>'
    '<param name="playback_position" value="315"/>'
    '<param name="playback_duration" value="6000"/>'
    '<param name="playback_volume" value="80"/>'
    "</command_result>"
)

_XML_V6_PAUSED = _XML_V6_PLAYING.replace('value="playing"', 'value="paused"').replace(
    'value="256"', 'value="0"'
)


@respx.mock
def test_protocol_v6_without_command_status_supports_bar_pause_seek_and_save(
    tmp_path: Path, monkeypatch
):
    """Un Dune HD r24 (protocol_version=6) omet command_status sur cmd=status."""
    engine = create_engine(f"sqlite:///{tmp_path}/v6_dune.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)

    with Session(engine) as s:
        movie = MovieModel(title="Oklahoma Honey", year=2026, duration_seconds=6000)
        s.add(movie)
        s.commit()
        s.refresh(movie)
        movie_id = movie.id

    route = respx.get("http://192.168.1.4/cgi-bin/do").mock(
        side_effect=[
            # 1) GET /remote/dunehd/bar
            httpx.Response(200, text=_XML_V6_PLAYING),
            # 2) POST /remote/dunehd/play-pause (status + set_playback_state speed=0 + refresh)
            httpx.Response(200, text=_XML_V6_PLAYING),
            httpx.Response(200, text=_XML_V6_PAUSED),
            httpx.Response(200, text=_XML_V6_PAUSED),
            # 3) POST /remote/dunehd/seek delta=+30 (status + set_playback_state position=345 + refresh)
            httpx.Response(200, text=_XML_V6_PAUSED),
            httpx.Response(200, text=_XML_V6_PAUSED),
            httpx.Response(200, text=_XML_V6_PAUSED),
            # 4) poll_once sauvegarde position en base
            httpx.Response(200, text=_XML_V6_PLAYING),
        ]
    )
    dunehd_tracker.set_active_session(
        ActiveDuneSession(
            profile=DUNE_PROFILE,
            viewer_name="JP",
            entity_type="movie",
            entity_id=movie_id,
            title="Oklahoma Honey",
        )
    )
    try:
        client = _lan_client()

        bar = client.get("/remote/dunehd/bar")
        assert bar.status_code == 200
        assert "05:15" in bar.text
        assert "1:40:00" in bar.text
        assert "dunehd-remote-progress-track" in bar.text

        paused = client.post("/remote/dunehd/play-pause")
        assert paused.status_code == 200
        assert "Reprendre" in paused.text

        sought = client.post("/remote/dunehd/seek", data={"delta": "30"})
        assert sought.status_code == 200

        # Vérifier les commandes effectivement envoyées au DuneHD
        sent = [dict(call.request.url.params) for call in route.calls]
        assert {"cmd": "set_playback_state", "speed": "0"} in sent
        assert {"cmd": "set_playback_state", "position": "345"} in sent

        # Vérifier la sauvegarde de position en base via poll_once()
        assert dunehd_tracker.poll_once() is True
        with Session(engine) as s:
            st = viewer_state.get_state(s, "JP", "movie", movie_id)
            assert st.position_seconds == 315
            assert st.duration_seconds == 6000
    finally:
        dunehd_tracker.set_active_session(None)


@respx.mock
def test_startup_grace_keeps_bar_alive_while_dune_leaves_standby():
    """Pendant les premières secondes après play, standby/navigator ne tue pas la barre."""
    respx.get("http://192.168.1.4/cgi-bin/do").mock(
        return_value=httpx.Response(200, text=_XML_V6_STANDBY)
    )
    dunehd_tracker.set_active_session(
        ActiveDuneSession(
            profile=DUNE_PROFILE,
            viewer_name="JP",
            entity_type="movie",
            entity_id=99,
            title="Chargement...",
        )
    )
    try:
        client = _lan_client()
        resp = client.get("/remote/dunehd/bar")
        assert resp.status_code == 200
        assert "Chargement..." in resp.text
        assert dunehd_tracker.active_session is not None
        assert dunehd_tracker.poll_once() is True
    finally:
        dunehd_tracker.set_active_session(None)


def test_base_html_refreshes_dunehd_bar_on_mobile_screen_wake():
    """Au réveil de l'écran mobile (visibilitychange), la barre DuneHD se recharge."""
    root = Path(__file__).resolve().parents[3]
    base_html = (root / "src/web/templates/base.html").read_text(encoding="utf-8")
    assert "dunehdRefresh" in base_html
    assert "visibilitychange" in base_html
