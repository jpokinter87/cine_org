"""Tests TDD reproduisant les bugs de reprise de lecture (mpv IPC + rafraîchissement + suppression)."""

from __future__ import annotations

import json
import socket
import threading
from pathlib import Path
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import MovieModel
from src.services import viewer_state
from src.services.player.mpv_ipc import query_mpv_progress
from src.web.app import app
from src.web.routes.library import player as player_routes
from src.web.viewer import VIEWER_COOKIE_NAME


def test_mpv_ipc_ignores_async_seek_events_before_response(tmp_path: Path):
    """Un vrai mpv émet des événements (seek, playback-restart) sur son socket IPC.

    query_mpv_progress doit les ignorer et lire la réponse correspondant à request_id.
    """
    sock_path = tmp_path / "mpv_events.sock"
    ready = threading.Event()

    def _fake_mpv_with_events():
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(sock_path))
        srv.listen(2)
        srv.settimeout(2.0)
        ready.set()
        try:
            conn, _ = srv.accept()
            with conn:
                # Événements spontanés envoyés par mpv avant même toute réponse
                conn.sendall(b'{"event":"seek"}\n{"event":"playback-restart"}\n')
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
                        req_id = req.get("request_id")
                        # Intercaler un événement asynchrone juste avant la réponse
                        conn.sendall(b'{"event":"property-change","name":"pause"}\n')
                        val = 5320.4 if prop == "time-pos" else 7200.0
                        resp = {"data": val, "error": "success"}
                        if req_id is not None:
                            resp["request_id"] = req_id
                        conn.sendall((json.dumps(resp) + "\n").encode("utf-8"))
        finally:
            srv.close()

    thread = threading.Thread(target=_fake_mpv_with_events, daemon=True)
    thread.start()
    ready.wait(timeout=2.0)

    progress = query_mpv_progress(sock_path, timeout=1.0)
    thread.join(timeout=2.0)

    assert progress == (5320, 7200)


def test_play_status_emits_playback_ended_trigger_when_process_finishes():
    """À la fermeture du lecteur, play-status émet HX-Trigger: playbackEnded."""
    fake_proc = MagicMock()
    fake_proc.poll.return_value = 0
    fake_proc.returncode = 0
    fake_proc.stderr = None

    pid = 998877
    player_routes._active_players[pid] = (fake_proc, False, "Local")
    try:
        client = TestClient(app)
        resp = client.get(f"/library/play-status/{pid}?entity_type=movies&entity_id=42")
        assert resp.status_code == 200
        assert "playbackEnded" in resp.headers.get("HX-Trigger", "")
    finally:
        player_routes._active_players.pop(pid, None)


def test_home_resume_card_has_dismiss_button_and_resume_section_endpoint(
    tmp_path: Path, monkeypatch
):
    """Chaque carte Reprendre la lecture propose un bouton × et /resume-section recharge la zone."""
    engine = create_engine(f"sqlite:///{tmp_path}/resume_dismiss.db")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(database, "_engine", engine)
    monkeypatch.setenv("CINEORG_VIEWER_PROFILES", "JP,Patricia")

    with Session(engine) as s:
        movie = MovieModel(title="Film Test", year=2024, duration_seconds=6000)
        s.add(movie)
        s.commit()
        s.refresh(movie)
        movie_id = movie.id
        viewer_state.save_playback_position(s, "JP", "movie", movie_id, 1800, 6000)

    client = TestClient(app, cookies={VIEWER_COOKIE_NAME: "JP"})

    # La page d'accueil écoute playbackEnded et affiche l'onglet Lectures en cours (compteur 1)
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "playbackEnded" in r_home.text
    assert "Lectures en cours" in r_home.text
    assert '<span class="salon-tab-count">1</span>' in r_home.text

    # L'onglet Lectures en cours affiche le bouton de retrait, le timecode, et isole hx-target="this"
    r_tab = client.get("/home-shelf?shelf=resume")
    assert r_tab.status_code == 200
    assert "/library/playback/clear" in r_tab.text
    assert "30:00" in r_tab.text
    # Le bouton Reprendre cible uniquement lui-même (évite d'écraser toute la section par héritage HTMX)
    play_btn = r_tab.text.split('class="salon-resume-play"')[1].split("</button>")[0]
    assert 'hx-target="this"' in play_btn
    assert '<section class="salon-section">' in r_tab.text
    assert 'hx-disinherit="hx-target hx-swap"' in r_home.text

    # Mise à jour en base -> /home-shelf?shelf=resume renvoie immédiatement le nouveau timecode
    with Session(engine) as s:
        viewer_state.save_playback_position(s, "JP", "movie", movie_id, 2700, 6000)
    r_sec = client.get("/home-shelf?shelf=resume")
    assert r_sec.status_code == 200
    assert "45:00" in r_sec.text
    assert "30:00" not in r_sec.text

    # Retrait via POST /library/playback/clear -> émet playbackEnded et vide l'onglet
    r_clear = client.post(
        "/library/playback/clear",
        data={"entity_type": "movie", "entity_id": str(movie_id)},
    )
    assert r_clear.status_code == 200
    assert "playbackEnded" in r_clear.headers.get("HX-Trigger", "")

    r_sec_empty = client.get("/home-shelf?shelf=resume")
    assert r_sec_empty.status_code == 200
    assert "Film Test" not in r_sec_empty.text
    assert "salon-tab-count" not in r_sec_empty.text
