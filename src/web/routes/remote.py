"""Routes LAN pour la télécommande DuneHD et la sélection du profil spectateur."""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ...services.player.dunehd_player import DuneHDPlayer, DuneHDStatus
from ...services.player.dunehd_tracker import dunehd_tracker
from ...services.viewer_state import format_timestamp
from ..deps import templates
from ..viewer import (
    VIEWER_COOKIE_MAX_AGE,
    VIEWER_COOKIE_NAME,
    get_viewer_profiles,
)

router = APIRouter()


@router.post("/viewer/select")
async def select_viewer(request: Request, viewer: str = Form(...)):
    """Sélectionne le profil spectateur actif via cookie HTTP (accessible sur le LAN)."""
    profiles = get_viewer_profiles()
    chosen = viewer.strip() if viewer and viewer.strip() in profiles else profiles[0]

    if request.headers.get("HX-Request"):
        response: Response = Response(status_code=204, headers={"HX-Refresh": "true"})
    else:
        referer = request.headers.get("referer") or "/"
        response = RedirectResponse(url=referer, status_code=303)

    response.set_cookie(
        key=VIEWER_COOKIE_NAME,
        value=chosen,
        max_age=VIEWER_COOKIE_MAX_AGE,
        samesite="lax",
        path="/",
    )
    return response


async def _render_dunehd_bar(
    request: Request, *, status: Optional[DuneHDStatus] = None
) -> HTMLResponse:
    """Rend le fragment de la barre flottante si une session DuneHD est active."""
    sess = dunehd_tracker.active_session
    if sess is None:
        return HTMLResponse("")

    if status is None:
        player = DuneHDPlayer(sess.profile)
        status = await asyncio.to_thread(player.get_status)
        sess.last_status = status

    if status.is_playing:
        sess.has_started_playing = True
    elif status.ok and not sess.is_in_startup_grace():
        dunehd_tracker.set_active_session(None)
        return HTMLResponse("")

    return templates.TemplateResponse(
        request,
        "remote/_dunehd_bar.html",
        {
            "session": sess,
            "status": status,
            "pos_label": format_timestamp(status.position_seconds),
            "dur_label": format_timestamp(status.duration_seconds),
        },
    )


@router.get("/remote/dunehd/bar")
async def dunehd_bar(request: Request):
    """Retourne la barre flottante de télécommande DuneHD (vide si rien ne tourne)."""
    return await _render_dunehd_bar(request)


@router.post("/remote/dunehd/play-pause")
async def dunehd_play_pause(request: Request):
    """Bascule lecture/pause sur le DuneHD actif."""
    sess = dunehd_tracker.active_session
    if sess is None:
        return HTMLResponse("")
    player = DuneHDPlayer(sess.profile)
    await asyncio.to_thread(player.toggle_play_pause)
    return await _render_dunehd_bar(request)


@router.post("/remote/dunehd/seek")
async def dunehd_seek(
    request: Request,
    delta: Optional[int] = Form(None),
    position: Optional[int] = Form(None),
):
    """Avance/recule de `delta` secondes ou se positionne à `position`."""
    sess = dunehd_tracker.active_session
    if sess is None:
        return HTMLResponse("")
    player = DuneHDPlayer(sess.profile)
    if position is not None:
        await asyncio.to_thread(player.seek, position)
    elif delta is not None:
        await asyncio.to_thread(player.seek_relative, delta)
    return await _render_dunehd_bar(request)


@router.post("/remote/dunehd/audio")
async def dunehd_audio(request: Request, track: int = Form(...)):
    """Change la piste audio sur le DuneHD actif."""
    sess = dunehd_tracker.active_session
    if sess is None:
        return HTMLResponse("")
    player = DuneHDPlayer(sess.profile)
    await asyncio.to_thread(player.set_audio_track, track)
    return await _render_dunehd_bar(request)


@router.post("/remote/dunehd/subtitles")
async def dunehd_subtitles(request: Request, track: int = Form(...)):
    """Change la piste de sous-titres sur le DuneHD actif."""
    sess = dunehd_tracker.active_session
    if sess is None:
        return HTMLResponse("")
    player = DuneHDPlayer(sess.profile)
    await asyncio.to_thread(player.set_subtitle_track, track)
    return await _render_dunehd_bar(request)


@router.post("/remote/dunehd/volume")
async def dunehd_volume(request: Request, level: int = Form(...)):
    """Règle le volume du DuneHD actif (0..100)."""
    sess = dunehd_tracker.active_session
    if sess is None:
        return HTMLResponse("")
    player = DuneHDPlayer(sess.profile)
    await asyncio.to_thread(player.set_volume, level)
    return await _render_dunehd_bar(request)


@router.post("/remote/dunehd/stop")
async def dunehd_stop(request: Request):
    """Sauvegarde la position courante en base AVANT d'arrêter le DuneHD."""
    sess = dunehd_tracker.active_session
    if sess is None:
        return HTMLResponse("")
    # 1) Sauvegarder la position tant que le Dune lit encore le fichier
    await asyncio.to_thread(dunehd_tracker.save_current_position)
    # 2) Arrêter la lecture et nettoyer la session
    player = DuneHDPlayer(sess.profile)
    await asyncio.to_thread(player.stop)
    dunehd_tracker.cancel_task()
    dunehd_tracker.set_active_session(None)
    return HTMLResponse("", headers={"HX-Trigger": "playbackEnded"})
