"""Tests unitaires Lot 3 (Étape 2) : sauvegarde/reprise de lecture (mpv IPC, SSH, DuneHD)."""

from __future__ import annotations

import json
import socket
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import respx
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import EpisodeModel, MovieModel, SeriesModel
from src.services import viewer_state
from src.services.player.dunehd_player import DuneHDPlayer, DuneHDResult
from src.services.player.dunehd_tracker import ActiveDuneSession, DuneHDTracker
from src.services.player.mpv_ipc import query_mpv_progress
from src.web.app import app
from src.web.routes.library import player as player_routes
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
    '<param name="subtitles_track.1.lang" value="eng"/>'
    "</command_result>"
)

_XML_STATUS_NAVIGATOR = (
    '<?xml version="1.0"?>'
    "<command_result>"
    '<param name="command_status" value="ok"/>'
    '<param name="player_state" value="navigator"/>'
    "</command_result>"
)

_XML_OK = (
    '<?xml version="1.0"?>'
    "<command_result>"
    '<param name="command_status" value="ok"/>'
    '<param name="player_state" value="file_playback"/>'
    "</command_result>"
)


# --- mpv JSON IPC ---------------------------------------------------------


def test_mpv_ipc_reads_time_pos_and_duration(tmp_path: Path):
    sock_path = tmp_path / "mpv.sock"
    ready = threading.Event()

    def _fake_mpv_server():
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(sock_path))
        srv.listen(2)
        srv.settimeout(2.0)
        ready.set()
        try:
            conn, _ = srv.accept()
            with conn:
                buf = b""
                while True:
                    chunk = conn.recv(1024)
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        req = json.loads(line.decode("utf-8"))
                        prop = req["command"][1]
                        val = 1234.7 if prop == "time-pos" else 7200.2
                        resp = json.dumps({"data": val, "error": "success"}) + "\n"
                        conn.sendall(resp.encode("utf-8"))
        finally:
            srv.close()

    thread = threading.Thread(target=_fake_mpv_server, daemon=True)
    thread.start()
    ready.wait(timeout=2.0)

    progress = query_mpv_progress(sock_path, timeout=1.0)
    thread.join(timeout=2.0)

    assert progress == (1234, 7200)


def test_mpv_ipc_missing_socket_returns_none(tmp_path: Path):
    assert query_mpv_progress(tmp_path / "missing.sock", timeout=0.2) is None


# --- Lancement local / SSH avec reprise -----------------------------------


@patch("src.web.routes.library.player.subprocess.Popen")
def test_launch_local_passes_start_and_ipc_for_mpv(mock_popen):
    mock_popen.return_value = MagicMock(pid=101)
    player_routes._launch_local(
        "mpv",
        Path("/video/film.mkv"),
        start_seconds=1200,
        ipc_socket=Path("/tmp/cineorg_test.sock"),
    )
    args = mock_popen.call_args[0][0]
    assert args == [
        "mpv",
        "--start=1200",
        "--input-ipc-server=/tmp/cineorg_test.sock",
        "--",
        "/video/film.mkv",
    ]


@patch("src.web.routes.library.player.subprocess.Popen")
def test_launch_ssh_linux_passes_start_seconds(mock_popen):
    mock_popen.return_value = MagicMock(pid=102)
    profile = {
        "name": "Xubuntu",
        "command": "env DISPLAY=:0 mpv",
        "target": "remote",
        "ssh_host": "192.168.1.20",
        "ssh_user": "patricia",
        "local_path_prefix": "/video",
        "remote_path_prefix": "/mnt/video",
    }
    player_routes._launch_ssh(profile, Path("/video/film.mkv"), start_seconds=645)
    args = mock_popen.call_args[0][0]
    assert args[0] == "ssh"
    remote_cmd = args[-1]
    assert "--start=645" in remote_cmd
    assert "/mnt/video/film.mkv" in remote_cmd


@patch("src.web.routes.library.player.subprocess.Popen")
def test_launch_ssh_windows_writes_start_line_to_queue(mock_popen):
    mock_popen.return_value = MagicMock(pid=103)
    profile = {
        "name": "Willow",
        "command": "mpv",
        "target": "remote",
        "ssh_host": "192.168.1.27",
        "ssh_user": "Willow",
        "local_path_prefix": "/media/NAS64",
        "remote_path_prefix": "\\\\192.168.1.33\\nas64",
    }
    player_routes._launch_ssh(
        profile, Path("/media/NAS64/Films/Alien.mkv"), start_seconds=780
    )
    args = mock_popen.call_args[0][0]
    assert args[0] == "scp"
    tmp = Path(args[-2])
    content = tmp.read_text(encoding="utf-8")
    tmp.unlink()
    assert content == "\\\\192.168.1.33\\nas64\\Films\\Alien.mkv\nstart=780"


# --- DuneHDPlayer étendu --------------------------------------------------


@respx.mock
def test_dunehd_play_with_start_seconds():
    route = respx.get("http://192.168.1.4/cgi-bin/do").mock(
        return_value=httpx.Response(200, text=_XML_OK)
    )
    player = DuneHDPlayer(DUNE_PROFILE)
    res = player.play(Path("/storage/Films/Action/Film.mkv"), start_seconds=900)
    assert res.ok is True
    params = route.calls.last.request.url.params
    assert params["cmd"] == "start_file_playback"
    assert params["position"] == "900"


@respx.mock
def test_dunehd_get_status_parses_progress_and_tracks():
    respx.get("http://192.168.1.4/cgi-bin/do").mock(
        return_value=httpx.Response(200, text=_XML_STATUS_PLAYING)
    )
    player = DuneHDPlayer(DUNE_PROFILE)
    status = player.get_status()

    assert status.ok is True
    assert status.is_playing is True
    assert status.is_paused is False
    assert status.position_seconds == 1234
    assert status.duration_seconds == 5400
    assert status.volume == 80
    assert status.current_audio_track == 0
    assert [(t.index, t.lang, t.codec) for t in status.audio_tracks] == [
        (0, "fre", "DTS"),
        (1, "eng", "AC3"),
    ]
    assert status.current_subtitle_track == 0
    assert [(t.index, t.lang) for t in status.subtitle_tracks] == [
        (0, "fre"),
        (1, "eng"),
    ]


@respx.mock
def test_dunehd_control_commands():
    route = respx.get("http://192.168.1.4/cgi-bin/do").mock(
        side_effect=[
            httpx.Response(200, text=_XML_OK),  # pause
            httpx.Response(200, text=_XML_OK),  # resume
            httpx.Response(200, text=_XML_STATUS_PLAYING),  # seek_relative -> status
            httpx.Response(200, text=_XML_OK),  # seek_relative -> set_playback_position
            httpx.Response(200, text=_XML_OK),  # audio
            httpx.Response(200, text=_XML_OK),  # subtitles
            httpx.Response(200, text=_XML_OK),  # volume
            httpx.Response(200, text=_XML_OK),  # stop
        ]
    )
    player = DuneHDPlayer(DUNE_PROFILE)
    assert player.pause().ok is True
    assert route.calls[-1].request.url.params["cmd"] == "set_playback_state"
    assert route.calls[-1].request.url.params["speed"] == "0"

    assert player.resume().ok is True
    assert route.calls[-1].request.url.params["speed"] == "256"

    assert player.seek_relative(30).ok is True
    assert route.calls[-1].request.url.params["cmd"] == "set_playback_state"
    assert route.calls[-1].request.url.params["position"] == "1264"

    assert player.set_audio_track(1).ok is True
    assert route.calls[-1].request.url.params["audio_track"] == "1"

    assert player.set_subtitle_track(0).ok is True
    assert route.calls[-1].request.url.params["subtitles_track"] == "0"

    assert player.set_volume(65).ok is True
    assert route.calls[-1].request.url.params["volume"] == "65"

    assert player.stop().ok is True
    assert route.calls[-1].request.url.params["cmd"] == "main_screen"


# --- DuneHDTracker --------------------------------------------------------


@respx.mock
def test_dunehd_tracker_persists_progress_applies_fallback_seek_and_finishes(
    tmp_path: Path, monkeypatch
):
    engine = create_engine(f"sqlite:///{tmp_path}/tracker.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)

    with Session(engine) as s:
        movie = MovieModel(title="Blade Runner", year=1982, duration_seconds=7000)
        s.add(movie)
        s.commit()
        s.refresh(movie)
        movie_id = movie.id

    xml_start_zero = _XML_STATUS_PLAYING.replace('value="1234"', 'value="2"')
    xml_near_end = _XML_STATUS_PLAYING.replace(
        'value="1234"', 'value="5000"'
    )  # 5000 / 5400 = 92.6% >= 90%

    route = respx.get("http://192.168.1.4/cgi-bin/do").mock(
        side_effect=[
            httpx.Response(200, text=xml_start_zero),  # poll 1: pos=2 -> fallback seek
            httpx.Response(200, text=_XML_OK),  # fallback seek(1200)
            httpx.Response(200, text=_XML_STATUS_PLAYING),  # poll 2: pos=1234 -> save
            httpx.Response(200, text=xml_near_end),  # poll 3: >= 90% -> auto watched
            httpx.Response(200, text=_XML_STATUS_NAVIGATOR),  # poll 4: 1er idle
            httpx.Response(200, text=_XML_STATUS_NAVIGATOR),  # poll 5: 2e idle -> stop
        ]
    )

    tracker = DuneHDTracker()
    tracker.set_active_session(
        ActiveDuneSession(
            profile=DUNE_PROFILE,
            viewer_name="Patricia",
            entity_type="movie",
            entity_id=movie_id,
            title="Blade Runner",
            pending_seek_seconds=1200,
        )
    )

    # Poll 1 : Dune a démarré à 2s malgré pending_seek=1200 -> applique seek(1200)
    assert tracker.poll_once() is True
    assert route.calls[-1].request.url.params["cmd"] == "set_playback_state"
    assert route.calls[-1].request.url.params["position"] == "1200"
    assert tracker.active_session.pending_seek_seconds == 0

    # Poll 2 : sauvegarde 1234s pour Patricia
    assert tracker.poll_once() is True
    with Session(engine) as s:
        st = viewer_state.get_state(s, "Patricia", "movie", movie_id)
        assert st.position_seconds == 1234
        assert st.watched is False

    # Poll 3 : >= 90% -> auto-marqué Vu et position remise à 0
    assert tracker.poll_once() is True
    with Session(engine) as s:
        st = viewer_state.get_state(s, "Patricia", "movie", movie_id)
        assert st.watched is True
        assert st.position_seconds == 0

    # Poll 4 & 5 : 2 retours consécutifs au navigateur -> session terminée
    assert tracker.poll_once() is True
    assert tracker.poll_once() is False
    assert tracker.active_session is None


# --- Routes Web playback position / resume / HX-Trigger -------------------


def test_playback_position_routes_and_movie_resume(tmp_path: Path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/routes.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)

    video = tmp_path / "Films" / "Action" / "Interstellar.mkv"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"fake")

    with Session(engine) as s:
        movie = MovieModel(
            title="Interstellar",
            year=2014,
            duration_seconds=10000,
            file_path=str(video),
        )
        s.add(movie)
        s.commit()
        s.refresh(movie)
        movie_id = movie.id

    client = TestClient(app, cookies={VIEWER_COOKIE_NAME: "Patricia"})

    # Sauvegarde manuelle
    resp = client.post(
        "/library/playback/position",
        data={
            "entity_type": "movie",
            "entity_id": str(movie_id),
            "position_seconds": "1845",
            "duration_seconds": "10000",
        },
    )
    assert resp.status_code == 200
    with Session(engine) as s:
        assert (
            viewer_state.get_state(s, "Patricia", "movie", movie_id).position_seconds
            == 1845
        )

    # Lancement sur DuneHD avec resume=1 (défaut) -> transmet start_seconds=1845 et HX-Trigger
    captured: dict = {}

    class _FakeDune:
        def __init__(self, profile):
            captured["profile"] = profile

        def play(self, path, start_seconds: int = 0):
            captured["path"] = path
            captured["start_seconds"] = start_seconds
            return DuneHDResult(ok=True, player_state="file_playback", error=None)

    monkeypatch.setattr(player_routes, "DuneHDPlayer", _FakeDune)
    monkeypatch.setattr(player_routes, "get_profile_by_name", lambda _n: DUNE_PROFILE)
    monkeypatch.setattr(
        player_routes.dunehd_tracker, "start_tracking", lambda sess: None
    )

    resp_resume = client.post(
        f"/library/movies/{movie_id}/play?profile=DuneHD&resume=1",
    )
    assert resp_resume.status_code == 200
    assert captured["start_seconds"] == 1845
    assert "dunehdStarted" in resp_resume.headers.get("HX-Trigger", "")

    # Lancement avec resume=0 -> start_seconds=0
    resp_restart = client.post(
        f"/library/movies/{movie_id}/play?profile=DuneHD&resume=0",
    )
    assert resp_restart.status_code == 200
    assert captured["start_seconds"] == 0

    # Effacement manuel de la position
    resp_clear = client.post(
        "/library/playback/clear",
        data={"entity_type": "movie", "entity_id": str(movie_id)},
    )
    assert resp_clear.status_code == 200
    with Session(engine) as s:
        assert (
            viewer_state.get_state(s, "Patricia", "movie", movie_id).position_seconds
            == 0
        )


def test_series_play_picks_resume_or_next_unwatched_episode(
    tmp_path: Path, monkeypatch
):
    engine = create_engine(f"sqlite:///{tmp_path}/series_resume.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)

    ep1_file = tmp_path / "ep1.mkv"
    ep2_file = tmp_path / "ep2.mkv"
    ep1_file.write_bytes(b"1")
    ep2_file.write_bytes(b"2")

    with Session(engine) as s:
        series = SeriesModel(title="Severance", year=2022)
        s.add(series)
        s.commit()
        s.refresh(series)
        ep1 = EpisodeModel(
            series_id=series.id,
            season_number=1,
            episode_number=1,
            title="E1",
            file_path=str(ep1_file),
        )
        ep2 = EpisodeModel(
            series_id=series.id,
            season_number=1,
            episode_number=2,
            title="E2",
            file_path=str(ep2_file),
        )
        s.add_all([ep1, ep2])
        s.commit()
        s.refresh(ep1)
        s.refresh(ep2)
        # JP a vu ep1 et a une reprise sur ep2 à 600s
        viewer_state.toggle_watched(s, "JP", "episode", ep1.id)
        viewer_state.save_playback_position(s, "JP", "episode", ep2.id, 600, 3000)
        series_id = series.id

    launched: dict = {}

    def _fake_launch(file_path, profile_name=None, symlink_path=None, **kwargs):
        launched["file_path"] = file_path
        launched["kwargs"] = kwargs
        return (555, False, "Local")

    monkeypatch.setattr(player_routes, "_launch_player", _fake_launch)

    client = TestClient(app)
    resp = client.post(f"/library/series/{series_id}/play")
    assert resp.status_code == 200
    assert launched["file_path"] == ep2_file
    assert launched["kwargs"].get("start_seconds") == 600
