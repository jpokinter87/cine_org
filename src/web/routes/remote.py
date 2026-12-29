"""Routes LAN pour la télécommande DuneHD et la sélection du profil spectateur."""

from __future__ import annotations

import asyncio
import time
from typing import Optional

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ...infrastructure.persistence.database import get_session, session_scope
from ...infrastructure.persistence.models import EpisodeModel, SeriesModel
from ...services.player.dunehd_player import DuneHDPlayer, DuneHDStatus
from ...services.player.dunehd_tracker import ActiveDuneSession, dunehd_tracker
from ...services.player.track_selector import (
    build_display_tracks,
    choose_preferred_tracks,
    probe_media_tracks,
)
from ...services.viewer_state import AUTO_WATCHED_RATIO, format_timestamp
from ..deps import templates
from ..viewer import (
    VIEWER_COOKIE_MAX_AGE,
    VIEWER_COOKIE_NAME,
    get_viewer_profiles,
)
from .library.player import _dune_path, _resolve_video_path, find_next_episode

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
    request: Request,
    *,
    status: Optional[DuneHDStatus] = None,
    trigger_refresh: bool = False,
) -> HTMLResponse:
    """Rend le fragment de la barre flottante si une session DuneHD est active."""
    sess = dunehd_tracker.active_session
    if sess is None:
        return HTMLResponse("")

    headers = {"HX-Trigger": "playbackEnded"} if trigger_refresh else None

    # Mode « épisode terminé → proposer l'épisode suivant »
    if sess.finished_at is not None:
        if not sess.is_finished_banner_active():
            dunehd_tracker.set_active_session(None)
            return HTMLResponse("", headers=headers)
        return templates.TemplateResponse(
            request,
            "remote/_dunehd_bar.html",
            {
                "session": sess,
                "status": sess.last_status or DuneHDStatus(ok=True),
                "pos_label": "00:00",
                "dur_label": "00:00",
                "finished": True,
            },
            headers=headers,
        )

    if status is None:
        player = DuneHDPlayer(sess.profile)
        status = await asyncio.to_thread(player.get_status)
        sess.last_status = status

    if status.is_playing:
        sess.has_started_playing = True
        if (
            status.duration_seconds > 0
            and (status.position_seconds / status.duration_seconds)
            >= AUTO_WATCHED_RATIO
        ):
            sess.reached_end = True
    elif status.ok and not sess.is_in_startup_grace():
        if sess.can_offer_next_episode():
            sess.finished_at = time.monotonic()
            return templates.TemplateResponse(
                request,
                "remote/_dunehd_bar.html",
                {
                    "session": sess,
                    "status": status,
                    "pos_label": format_timestamp(status.position_seconds),
                    "dur_label": format_timestamp(status.duration_seconds),
                    "finished": True,
                },
                headers={"HX-Trigger": "playbackEnded"},
            )
        dunehd_tracker.set_active_session(None)
        return HTMLResponse("", headers={"HX-Trigger": "playbackEnded"})

    probed_audio = sess.media_tracks.audio if sess.media_tracks else []
    probed_subs = sess.media_tracks.subtitles if sess.media_tracks else []
    display_audio_tracks = build_display_tracks(status.audio_tracks, probed_audio)
    display_subtitle_tracks = build_display_tracks(status.subtitle_tracks, probed_subs)

    current_audio_label = next(
        (
            t["label"]
            for t in display_audio_tracks
            if t["index"] == status.current_audio_track
        ),
        display_audio_tracks[0]["label"] if display_audio_tracks else "",
    )
    current_subtitle_label = next(
        (
            t["label"]
            for t in display_subtitle_tracks
            if t["index"] == status.current_subtitle_track
        ),
        "Aucun",
    )

    return templates.TemplateResponse(
        request,
        "remote/_dunehd_bar.html",
        {
            "session": sess,
            "status": status,
            "pos_label": format_timestamp(status.position_seconds),
            "dur_label": format_timestamp(status.duration_seconds),
            "finished": False,
            "display_audio_tracks": display_audio_tracks,
            "display_subtitle_tracks": display_subtitle_tracks,
            "current_audio_label": current_audio_label,
            "current_subtitle_label": current_subtitle_label,
        },
        headers=headers,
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
    sess.pending_audio_track = None
    player = DuneHDPlayer(sess.profile)
    await asyncio.to_thread(player.set_audio_track, track)
    return await _render_dunehd_bar(request)


@router.post("/remote/dunehd/subtitles")
async def dunehd_subtitles(request: Request, track: int = Form(...)):
    """Change la piste de sous-titres sur le DuneHD actif."""
    sess = dunehd_tracker.active_session
    if sess is None:
        return HTMLResponse("")
    sess.pending_subtitle_track = None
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


@router.post("/remote/dunehd/next")
async def dunehd_next_episode(request: Request):
    """Enchaîne directement sur l'épisode suivant sur le même boîtier DuneHD."""
    sess = dunehd_tracker.active_session
    if sess is None or sess.next_episode_id is None:
        return HTMLResponse("")

    if sess.finished_at is None:
        await asyncio.to_thread(dunehd_tracker.save_current_position)

    next_ep_id = sess.next_episode_id
    with session_scope(get_session) as db:
        ep = db.get(EpisodeModel, next_ep_id)
        if not ep or not ep.file_path:
            dunehd_tracker.cancel_task()
            dunehd_tracker.set_active_session(None)
            return HTMLResponse("", headers={"HX-Trigger": "playbackEnded"})
        series = db.get(SeriesModel, ep.series_id) if ep.series_id else None
        ep_code = f"S{ep.season_number:02d}E{ep.episode_number:02d}"
        ep_title = (
            f"{series.title} — {ep_code}" if series else f"{ep_code} — {ep.title}"
        )
        file_path = ep.file_path
        symlink_path = ep.symlink_path
        following = find_next_episode(db, ep)
        following_id = following.id if following else None
        following_code = (
            f"S{following.season_number:02d}E{following.episode_number:02d}"
            if following
            else None
        )
        following_title = (following.title or "") if following else None

    resolved = _resolve_video_path(file_path)
    if not resolved:
        return HTMLResponse("", headers={"HX-Trigger": "playbackEnded"})

    target = _dune_path(resolved, symlink_path)
    player = DuneHDPlayer(sess.profile)
    result = await asyncio.to_thread(player.play, target)
    if not result.ok:
        return await _render_dunehd_bar(request)

    tracks = await asyncio.to_thread(probe_media_tracks, resolved)
    sel = choose_preferred_tracks(tracks)
    dunehd_tracker.start_tracking(
        ActiveDuneSession(
            profile=sess.profile,
            viewer_name=sess.viewer_name,
            entity_type="episode",
            entity_id=next_ep_id,
            title=ep_title,
            next_episode_id=following_id,
            next_episode_code=following_code,
            next_episode_title=following_title,
            media_tracks=tracks,
            pending_audio_track=sel.audio_index,
            pending_subtitle_track=sel.subtitle_index,
        )
    )
    return await _render_dunehd_bar(
        request,
        status=DuneHDStatus(
            ok=True, player_state="file_playback", playback_state="initializing"
        ),
        trigger_refresh=True,
    )


@router.post("/remote/dunehd/dismiss")
async def dunehd_dismiss(request: Request):
    """Ferme le bandeau « Épisode terminé — Lancer suivant ? »."""
    dunehd_tracker.cancel_task()
    dunehd_tracker.set_active_session(None)
    return HTMLResponse("", headers={"HX-Trigger": "playbackEnded"})
