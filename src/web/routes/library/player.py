"""
Routes de lecture vidéo intégrée — lancement local ou distant (SSH) et suivi de statut.

Supporte les lectures simultanées sur différents profils.
"""

import asyncio
import contextvars
import html
import mimetypes
import os
import re
import shlex
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from loguru import logger
from sqlmodel import select

from ....infrastructure.persistence.database import get_session, session_scope
from ....infrastructure.persistence.models import (
    EpisodeModel,
    MovieModel,
    MoviePartModel,
    MovieVersionModel,
    SeriesModel,
)
from ....player_profiles import get_active_profile, get_profile_by_name, load_profiles
from ....services import viewer_state
from ....services.player.dunehd_player import DuneHDPlayer
from ....services.player.dunehd_tracker import ActiveDuneSession, dunehd_tracker
from ....services.player.mpv_ipc import query_mpv_progress
from ....services.player.track_selector import (
    choose_preferred_tracks,
    probe_media_tracks,
)
from ...viewer import get_current_viewer
from .helpers import _find_movie_file

router = APIRouter()


def _resolve_video_path(file_path: str | None) -> Path | None:
    """Resout un chemin video (symlink ou direct) vers le fichier physique."""
    if not file_path:
        return None
    path = Path(file_path)
    if path.is_symlink():
        path = path.resolve()
    return path if path.is_file() else None


_SSH_USER_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
_SSH_HOST_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9.-]*$")
_VALID_ENTITY_TYPES = frozenset(
    {
        "movies",
        "series",
        "episodes",
        "movie-parts",
        "movie-versions",
    }
)


def _prune_active_players() -> None:
    """Nettoie les processus terminés et ferme leurs pipes pour éviter les zombies/fuites FD."""
    finished = [
        pid
        for pid, (proc, _is_remote, _name) in list(_active_players.items())
        if proc is not None and proc.poll() is not None
    ]
    for pid in finished:
        entry = _active_players.pop(pid, None)
        if entry and entry[0] is not None and entry[0].stderr is not None:
            try:
                entry[0].stderr.close()
            except OSError:
                pass


# Stockage des processus en cours pour suivi (PID → (Popen|None, is_remote, profile_name))
# Popen=None correspond aux profils DuneHD (fire-and-forget, pas de process local à poller).
_active_players: dict[int, tuple[Optional[subprocess.Popen], bool, str]] = {}

# Erreurs DuneHD par pid synthétique (consommées par /play-status)
_dunehd_errors: dict[int, str] = {}

# Compteur de pid synthétique pour DuneHD (hors plage des vrais PIDs Linux < 4M)
_dunehd_pid_counter = 10_000_000

# Tâches asyncio actives de suivi mpv IPC (annulées au shutdown)
_mpv_monitor_tasks: set[asyncio.Task] = set()


@dataclass(frozen=True)
class _PlaybackContext:
    """Contexte temporaire de suivi de lecture (spectateur + entité ciblée)."""

    viewer_name: str
    entity_type: str  # "movie" | "episode"
    entity_id: int
    title: str
    next_episode_id: Optional[int] = None
    next_episode_code: Optional[str] = None
    next_episode_title: Optional[str] = None


def find_next_episode(session, episode: EpisodeModel) -> Optional[EpisodeModel]:
    """Retourne l'épisode principal suivant (avec fichier) d'une série, ou None."""
    if not episode or episode.series_id is None:
        return None
    if not isinstance(getattr(episode, "season_number", None), int) or not isinstance(
        getattr(episode, "episode_number", None), int
    ):
        return None
    candidates = session.exec(
        select(EpisodeModel)
        .where(
            EpisodeModel.series_id == episode.series_id,
            EpisodeModel.is_extra == False,  # noqa: E712
            EpisodeModel.file_path.is_not(None),  # type: ignore[union-attr]
        )
        .order_by(EpisodeModel.season_number, EpisodeModel.episode_number)
    ).all()
    current_key = (episode.season_number, episode.episode_number)
    for cand in candidates:
        if (
            cand.season_number,
            cand.episode_number,
        ) > current_key and cand.id is not None:
            return cand
    return None


_playback_ctx: contextvars.ContextVar[Optional[_PlaybackContext]] = (
    contextvars.ContextVar("_playback_ctx", default=None)
)


def _is_mpv_command(command: str) -> bool:
    """Vrai si la commande du lecteur invoque mpv."""
    if not command:
        return False
    tokens = shlex.split(command)
    return any(Path(tok).name.lower() in ("mpv", "mpv.exe") for tok in tokens)


async def stop_playback_monitors() -> None:
    """Annule proprement toutes les tâches de suivi mpv IPC et DuneHD au shutdown."""
    await dunehd_tracker.stop_tracking()
    tasks = [t for t in list(_mpv_monitor_tasks) if not t.done()]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _mpv_monitor_tasks.clear()


async def _monitor_mpv_ipc(
    proc: subprocess.Popen,
    socket_path: Path,
    ctx: _PlaybackContext,
    poll_interval: float = 1.0,
) -> None:
    """Interroge régulièrement le socket IPC mpv et persiste la position en base."""
    last_pos: Optional[int] = None
    last_dur: Optional[int] = None
    try:
        # Laisser mpv créer son socket IPC avant le 1er sondage
        await asyncio.sleep(0.8)
        while proc.poll() is None:
            progress = await asyncio.to_thread(query_mpv_progress, socket_path)
            if progress is not None:
                pos, dur = progress
                last_pos, last_dur = pos, dur
                try:
                    with session_scope() as db:
                        viewer_state.save_playback_position(
                            db,
                            ctx.viewer_name,
                            ctx.entity_type,
                            ctx.entity_id,
                            position_seconds=pos,
                            duration_seconds=dur,
                        )
                except Exception as exc:
                    logger.debug("Sauvegarde position mpv ignorée : {}", exc)
            await asyncio.sleep(poll_interval)
    finally:
        # Dernière sauvegarde si on a une position fraîche à la fermeture
        if last_pos is not None and last_pos > 0:
            try:
                with session_scope() as db:
                    viewer_state.save_playback_position(
                        db,
                        ctx.viewer_name,
                        ctx.entity_type,
                        ctx.entity_id,
                        position_seconds=last_pos,
                        duration_seconds=last_dur,
                    )
            except Exception as exc:
                logger.debug("Sauvegarde finale mpv ignorée : {}", exc)
        try:
            if socket_path.exists():
                socket_path.unlink()
        except OSError:
            pass


def _start_mpv_monitor(
    proc: subprocess.Popen, socket_path: Path, ctx: _PlaybackContext
) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(_monitor_mpv_ipc(proc, socket_path, ctx))
    _mpv_monitor_tasks.add(task)
    task.add_done_callback(_mpv_monitor_tasks.discard)


def _map_path(local_path: Path, profile: dict) -> str:
    """Remplace le préfixe local par le préfixe distant si configuré."""
    local_prefix = profile.get("local_path_prefix")
    remote_prefix = profile.get("remote_path_prefix")
    if not local_prefix or not remote_prefix:
        return str(local_path)
    path_str = str(local_path)
    if path_str.startswith(local_prefix):
        mapped = remote_prefix + path_str[len(local_prefix) :]
        # Chemins UNC Windows : convertir les / en \
        if remote_prefix.startswith("\\\\"):
            mapped = mapped.replace("/", "\\")
        return mapped
    return path_str


def _mpv_track_args(file_path: Path) -> list[str]:
    """Construit les options --aid / --sid mpv selon la règle FR + Forcé / VO + FR Complet."""
    tracks = probe_media_tracks(file_path)
    sel = choose_preferred_tracks(tracks)
    args: list[str] = []
    if sel.audio_index is not None:
        args.append(f"--aid={sel.audio_index + 1}")
    if sel.subtitle_index is not None:
        if sel.subtitle_index < 0:
            args.append("--sid=no")
        else:
            args.append(f"--sid={sel.subtitle_index + 1}")
    return args


def _launch_local(
    command: str,
    file_path: Path,
    start_seconds: int = 0,
    ipc_socket: Optional[Path] = None,
) -> subprocess.Popen:
    """Lance le lecteur en local (avec --start et --input-ipc-server pour mpv)."""
    _prune_active_players()
    ctx = _playback_ctx.get()
    is_mpv = _is_mpv_command(command)

    resolved_socket = ipc_socket
    if resolved_socket is None and ctx is not None and is_mpv:
        resolved_socket = Path(tempfile.gettempdir()) / (
            f"cineorg_mpv_{uuid.uuid4().hex[:12]}.sock"
        )

    argv = [command]
    if is_mpv:
        if start_seconds and start_seconds >= viewer_state.MIN_RESUME_SECONDS:
            argv.append(f"--start={int(start_seconds)}")
        if resolved_socket is not None:
            argv.append(f"--input-ipc-server={resolved_socket}")
        argv.extend(_mpv_track_args(file_path))
    argv.extend(["--", str(file_path)])

    proc = subprocess.Popen(
        argv,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if resolved_socket is not None:
        proc._cineorg_ipc_socket = resolved_socket  # type: ignore[attr-defined]
    return proc


def _launch_ssh(
    profile: dict, file_path: Path, start_seconds: int = 0
) -> subprocess.Popen:
    """Lance le lecteur sur une machine distante via SSH."""
    _prune_active_players()
    ssh_user = (profile.get("ssh_user") or "").strip()
    ssh_host = (profile.get("ssh_host") or "").strip()
    if not _SSH_USER_RE.match(ssh_user) or not _SSH_HOST_RE.match(ssh_host):
        raise ValueError("Paramètres SSH invalides (ssh_user ou ssh_host)")
    mapped = _map_path(file_path, profile)
    user_host = f"{ssh_user}@{ssh_host}"
    remote_prefix = profile.get("remote_path_prefix") or ""
    resume_pos = (
        int(start_seconds)
        if start_seconds and start_seconds >= viewer_state.MIN_RESUME_SECONDS
        else 0
    )
    if remote_prefix.startswith("\\\\"):
        # Windows : SCP du chemin dans le fichier queue lu par mpv_watcher.ps1
        # (SSH echo corrompt les accents, SCP préserve l'UTF-8)
        queue_content = f"{mapped}\nstart={resume_pos}" if resume_pos > 0 else mapped
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix="cineorg_mpv_",
            suffix=".txt",
            delete=False,
        ) as f:
            f.write(queue_content)
            tmp_path = Path(f.name)
        proc = subprocess.Popen(
            [
                "scp",
                "-o",
                "ConnectTimeout=5",
                "-o",
                "BatchMode=yes",
                "--",
                str(tmp_path),
                f"{user_host}:C:/Apps/mpv_queue.txt",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        # Attacher le fichier temporaire au process pour suppression au nettoyage
        proc._cineorg_tmp_file = tmp_path  # type: ignore[attr-defined]
        return proc
    cmd = (profile.get("command") or "mpv").strip()
    cmd_parts = shlex.split(cmd) if cmd else ["mpv"]
    if _is_mpv_command(cmd):
        if resume_pos > 0:
            cmd_parts.append(f"--start={resume_pos}")
        cmd_parts.extend(_mpv_track_args(file_path))
    quoted_cmd = " ".join(shlex.quote(arg) for arg in cmd_parts)
    remote_cmd = f"{quoted_cmd} -- {shlex.quote(mapped)}"
    return subprocess.Popen(
        [
            "ssh",
            "-o",
            "ConnectTimeout=5",
            "-o",
            "BatchMode=yes",
            "--",
            user_host,
            remote_cmd,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )


def _launch_dunehd(profile: dict, file_path: Path, start_seconds: int = 0) -> int:
    """Envoie l'ordre de lecture à un DuneHD. Retourne un pid synthétique.

    En cas d'erreur API, le message est stocké dans _dunehd_errors[pid] pour
    que /play-status puisse afficher le fragment d'erreur au poll suivant.
    """
    global _dunehd_pid_counter
    _dunehd_pid_counter += 1
    pid = _dunehd_pid_counter

    resume_pos = (
        int(start_seconds)
        if start_seconds and start_seconds >= viewer_state.MIN_RESUME_SECONDS
        else 0
    )
    player = DuneHDPlayer(profile)
    if resume_pos > 0:
        result = player.play(file_path, start_seconds=resume_pos)
    else:
        result = player.play(file_path)
    if not result.ok:
        _dunehd_errors[pid] = result.error or "Erreur DuneHD"
    else:
        ctx = _playback_ctx.get()
        if ctx is not None:
            tracks = probe_media_tracks(file_path)
            sel = choose_preferred_tracks(tracks)
            dunehd_tracker.start_tracking(
                ActiveDuneSession(
                    profile=profile,
                    viewer_name=ctx.viewer_name,
                    entity_type=ctx.entity_type,
                    entity_id=ctx.entity_id,
                    title=ctx.title,
                    pending_seek_seconds=resume_pos,
                    next_episode_id=ctx.next_episode_id,
                    next_episode_code=ctx.next_episode_code,
                    next_episode_title=ctx.next_episode_title,
                    media_tracks=tracks,
                    pending_audio_track=sel.audio_index,
                    pending_subtitle_track=sel.subtitle_index,
                )
            )
    return pid


def _dune_path(file_path: Path, symlink_path: str | None) -> Path:
    """Chemin à envoyer à la DuneHD : le lien symbolique, non résolu.

    La Dune lit le partage Samba du serveur de fichiers, qui héberge les liens
    symboliques (arborescence vidéo) ; les fichiers physiques sont sur un autre
    NAS et leur chemin n'existe pas dans ce partage. Repli sur le fichier
    physique si la fiche n'a pas de lien présent sur le disque.
    """
    if symlink_path:
        link = Path(symlink_path)
        if link.is_symlink() or link.exists():
            return link
    return file_path


def _launch_player(
    file_path: Path,
    profile_name: str | None = None,
    symlink_path: str | None = None,
    start_seconds: int = 0,
    ipc_socket: Optional[Path] = None,
) -> tuple[int, bool, str]:
    """Lance le lecteur selon le profil spécifié ou actif.

    Retourne (pid, is_remote, profile_name).
    Pour les profils dunehd, le pid est synthétique et la lecture est
    suivie par DuneHDTracker ; la Dune reçoit le lien symbolique
    (`symlink_path`) plutôt que le fichier physique.
    """
    if profile_name:
        profile = get_profile_by_name(profile_name)
        if not profile:
            profile = get_active_profile()
    else:
        profile = get_active_profile()

    resume_pos = (
        int(start_seconds)
        if start_seconds and start_seconds >= viewer_state.MIN_RESUME_SECONDS
        else 0
    )

    if profile.get("type") == "dunehd":
        target = _dune_path(file_path, symlink_path)
        if resume_pos > 0:
            pid = _launch_dunehd(profile, target, start_seconds=resume_pos)
        else:
            pid = _launch_dunehd(profile, target)
        _active_players[pid] = (None, True, profile["name"])
        return pid, True, profile["name"]

    is_remote = (
        profile["target"] == "remote"
        and profile.get("ssh_host")
        and profile.get("ssh_user")
    )
    if is_remote:
        if resume_pos > 0:
            proc = _launch_ssh(profile, file_path, start_seconds=resume_pos)
        else:
            proc = _launch_ssh(profile, file_path)
    else:
        if resume_pos > 0 or ipc_socket is not None:
            proc = _launch_local(
                profile["command"],
                file_path,
                start_seconds=resume_pos,
                ipc_socket=ipc_socket,
            )
        else:
            proc = _launch_local(profile["command"], file_path)
        sock_path = getattr(proc, "_cineorg_ipc_socket", None)
        ctx = _playback_ctx.get()
        if sock_path is not None and ctx is not None:
            _start_mpv_monitor(proc, sock_path, ctx)

    _active_players[proc.pid] = (proc, bool(is_remote), profile["name"])
    return proc.pid, bool(is_remote), profile["name"]


def _play_button_html(entity_type: str, entity_id: int) -> str:
    """Génère le bouton « Visionner » (bouton scindé) pour restaurer après lecture.

    Doit rester cohérent avec le template library/_play_btn.html : le corps lance
    directement (l'identité est injectée côté client), le chevron ▾ ouvre le popover
    pour un choix ponctuel (autre profil, DuneHD).
    """
    data = load_profiles()
    profiles = data.get("profiles", [])

    # Épisodes et parties de films multi-parties s'affichent en mode compact
    # (icône seule) ; restaurer la même apparence après lecture.
    is_episode = entity_type in ("episodes", "movie-parts", "movie-versions")
    btn_class = "lib-episode-play-btn" if is_episode else "play-btn"
    label = "" if is_episode else " Visionner"
    icon_sz = "14" if is_episode else "12"
    base = f"/library/{entity_type}/{entity_id}/play"

    play_icon = (
        f'<svg width="{icon_sz}" height="{icon_sz}" viewBox="0 0 24 24" fill="none"'
        f' stroke="currentColor" stroke-width="2">'
        f'<polygon points="5 3 19 12 5 21 5 3"/></svg>'
    )

    if len(profiles) <= 1:
        return (
            f'<button class="{btn_class}"'
            f' hx-post="{base}" hx-swap="outerHTML" title="Visionner">'
            f"{play_icon}{label}</button>"
        )

    caret = (
        '<svg class="play-caret-icon" width="11" height="11" viewBox="0 0 24 24"'
        ' fill="none" stroke="currentColor" stroke-width="2">'
        '<polyline points="6 9 12 15 18 9"/></svg>'
    )
    icon_local = (
        '<svg class="play-profile-icon" width="14" height="14" viewBox="0 0 24 24"'
        ' fill="none" stroke="currentColor" stroke-width="2">'
        '<rect x="2" y="3" width="20" height="14" rx="2"/>'
        '<line x1="8" y1="21" x2="16" y2="21"/>'
        '<line x1="12" y1="17" x2="12" y2="21"/></svg>'
    )
    icon_remote = (
        '<svg class="play-profile-icon" width="14" height="14" viewBox="0 0 24 24"'
        ' fill="none" stroke="currentColor" stroke-width="2">'
        '<rect x="2" y="7" width="20" height="15" rx="2"/>'
        '<polyline points="17 2 12 7 7 2"/></svg>'
    )
    icon_cast = (
        '<svg class="play-profile-icon" width="14" height="14" viewBox="0 0 24 24"'
        ' fill="none" stroke="currentColor" stroke-width="2">'
        '<path d="M2 16.1A5 5 0 0 1 5.9 20M2 12.05A9 9 0 0 1 9.95 20'
        'M2 8V6a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-6"/>'
        '<line x1="2" y1="20" x2="2.01" y2="20"/></svg>'
    )

    icon_phone = (
        '<svg class="play-profile-icon" width="14" height="14" viewBox="0 0 24 24"'
        ' fill="none" stroke="currentColor" stroke-width="2">'
        '<rect x="6" y="2" width="12" height="20" rx="2"/>'
        '<line x1="11" y1="18" x2="13" y2="18"/></svg>'
    )

    options_html = ""
    for p in profiles:
        name_url = quote(p["name"], safe="")  # valeur de query-string
        name_esc = html.escape(p["name"])  # affichage du label
        if p.get("type") == "dunehd":
            icon = icon_cast
            suffix = ' <span class="play-profile-default">→ mediacenter</span>'
        elif p.get("target") == "remote":
            icon = icon_remote
            suffix = ""
        else:
            icon = icon_local
            suffix = ""
        options_html += (
            f'<button class="play-profile-option"'
            f' hx-post="{base}?profile={name_url}"'
            f' hx-swap="outerHTML" hx-target="closest .play-wrapper"'
            f' onclick="event.stopPropagation()">'
            f"{icon} {name_esc}{suffix}</button>"
        )

    # Lecture sur le téléphone lui-même (VLC) — affichée sur écran tactile seulement
    options_html += (
        f'<button class="play-profile-option play-option-vlc"'
        f' data-stream="{base.removesuffix("/play")}/stream"'
        f' onclick="event.stopPropagation(); openInVlc(this)">'
        f"{icon_phone} Sur ce téléphone (VLC)</button>"
    )

    wrapper_class = (
        "play-wrapper play-wrapper-episode" if is_episode else "play-wrapper"
    )
    return (
        f'<span class="{wrapper_class}">'
        f'<button class="{btn_class} play-btn-launch"'
        f' hx-post="{base}" hx-swap="outerHTML"'
        f' hx-target="closest .play-wrapper" title="Visionner sur votre profil">'
        f"{play_icon}{label}</button>"
        f'<button class="{btn_class} play-btn-caret play-popover-trigger"'
        f' title="Choisir le lecteur" aria-label="Choisir le lecteur"'
        f' onclick="togglePlayPopover(this)">'
        f"{caret}</button>"
        f'<div class="play-profile-popover">{options_html}</div>'
        f"</span>"
    )


def _playing_html(
    pid: int, entity_type: str, entity_id: int, profile_name: str = ""
) -> str:
    """Fragment HTML avec polling status pendant la lecture."""
    safe_type = entity_type if entity_type in _VALID_ENTITY_TYPES else "movies"
    label = "Lecture en cours…"
    if profile_name:
        label = f"Lecture en cours… ({html.escape(profile_name)})"
    return (
        f'<span class="play-launched"'
        f' hx-get="/library/play-status/{pid}?entity_type={safe_type}'
        f'&entity_id={entity_id}"'
        f' hx-trigger="load delay:2s"'
        f' hx-swap="outerHTML">'
        f"{label}</span>"
    )


def _error_html(message: str, entity_type: str, entity_id: int) -> str:
    """Fragment HTML pour erreur de lecture (SSH échoué, etc.)."""
    safe_type = entity_type if entity_type in _VALID_ENTITY_TYPES else "movies"
    return (
        f'<span class="play-error"'
        f' hx-get="/library/play-status/0?entity_type={safe_type}'
        f'&entity_id={entity_id}"'
        f' hx-trigger="load delay:4s"'
        f' hx-swap="outerHTML">'
        f"{html.escape(message)}</span>"
    )


@router.get("/play-status/{pid}")
async def play_status(
    request: Request, pid: int, entity_type: str = "", entity_id: int = 0
):
    """Verifie si le lecteur tourne encore ; sinon retourne le bouton Visionner."""
    safe_type = entity_type if entity_type in _VALID_ENTITY_TYPES else "movies"
    if pid == 0:
        # PID 0 = erreur affichée temporairement, restaurer le bouton
        return HTMLResponse(
            _play_button_html(safe_type, entity_id),
            headers={"HX-Trigger": "playbackEnded"},
        )

    entry = _active_players.get(pid)
    if not entry:
        return HTMLResponse(
            _play_button_html(safe_type, entity_id),
            headers={"HX-Trigger": "playbackEnded"},
        )

    proc, is_remote, profile_name = entry

    # DuneHD (fire-and-forget) : pas de process à poller
    if proc is None:
        _active_players.pop(pid, None)
        error = _dunehd_errors.pop(pid, None)
        if error:
            return HTMLResponse(_error_html(f"DuneHD : {error}", safe_type, entity_id))
        return HTMLResponse(
            _play_button_html(safe_type, entity_id),
            headers={"HX-Trigger": "playbackEnded"},
        )

    if proc.poll() is None:
        # Processus encore vivant — continuer le polling
        return HTMLResponse(_playing_html(pid, safe_type, entity_id, profile_name))

    # Processus terminé — nettoyer
    _active_players.pop(pid, None)
    tmp_file = getattr(proc, "_cineorg_tmp_file", None)
    if tmp_file is not None:
        try:
            os.unlink(tmp_file)
        except OSError:
            pass

    # Vérifier les erreurs SSH
    stderr_output = ""
    if proc.stderr:
        try:
            stderr_output = proc.stderr.read().decode("utf-8", errors="replace").strip()
        finally:
            proc.stderr.close()

    if is_remote and proc.returncode != 0:
        if (
            "Connection refused" in stderr_output
            or "Connection timed out" in stderr_output
        ):
            msg = "Connexion SSH refusée"
        elif "Permission denied" in stderr_output:
            msg = "Authentification SSH refusée"
        elif "Could not resolve hostname" in stderr_output:
            msg = "Hôte SSH introuvable"
        else:
            msg = f"Erreur lecture (code {proc.returncode})"
        return HTMLResponse(_error_html(msg, safe_type, entity_id))

    return HTMLResponse(
        _play_button_html(safe_type, entity_id),
        headers={"HX-Trigger": "playbackEnded"},
    )


def _playing_response(
    pid: int, entity_type: str, entity_id: int, profile_name: str
) -> HTMLResponse:
    """Construit la HTMLResponse de lecture, avec HX-Trigger si DuneHD actif."""
    headers: dict[str, str] = {}
    entry = _active_players.get(pid)
    if entry is not None and entry[0] is None and pid not in _dunehd_errors:
        headers["HX-Trigger"] = "dunehdStarted"
    return HTMLResponse(
        _playing_html(pid, entity_type, entity_id, profile_name),
        headers=headers,
    )


def _call_launch_player(
    resolved: Path,
    *,
    profile_name: Optional[str],
    symlink_path: Optional[str],
    start_seconds: int = 0,
    ctx: Optional[_PlaybackContext] = None,
) -> tuple[int, bool, str]:
    token = _playback_ctx.set(ctx)
    try:
        if start_seconds and start_seconds >= viewer_state.MIN_RESUME_SECONDS:
            return _launch_player(
                resolved,
                profile_name=profile_name,
                symlink_path=symlink_path,
                start_seconds=int(start_seconds),
            )
        return _launch_player(
            resolved,
            profile_name=profile_name,
            symlink_path=symlink_path,
        )
    finally:
        _playback_ctx.reset(token)


@router.post("/movies/{movie_id}/play")
async def movie_play(
    request: Request,
    movie_id: int,
    profile: Optional[str] = None,
    resume: int = 1,
):
    """Lance le lecteur pour visionner un film (avec reprise automatique si resume=1)."""
    viewer = get_current_viewer(request)
    start_seconds = 0
    with session_scope(get_session) as session:
        movie = session.get(MovieModel, movie_id)
        if not movie:
            return Response(status_code=404)
        file_path = movie.file_path
        symlink_path = movie.symlink_path
        title = movie.title
        year = movie.year
        if resume:
            st = viewer_state.get_state(session, viewer, "movie", movie_id)
            start_seconds = st.position_seconds or 0

    resolved = _resolve_video_path(file_path)
    if not resolved:
        file_info = _find_movie_file(title, year)
        if file_info:
            resolved = _resolve_video_path(
                file_info.get("storage_path") or file_info.get("symlink_path")
            )
            symlink_path = symlink_path or file_info.get("symlink_path")

    if not resolved:
        return HTMLResponse(
            _error_html("Fichier vidéo introuvable", "movies", movie_id)
        )

    ctx = _PlaybackContext(
        viewer_name=viewer,
        entity_type="movie",
        entity_id=movie_id,
        title=title,
    )
    pid, _, pname = _call_launch_player(
        resolved,
        profile_name=profile,
        symlink_path=symlink_path,
        start_seconds=start_seconds,
        ctx=ctx,
    )
    return _playing_response(pid, "movies", movie_id, pname)


@router.post("/movie-parts/{part_id}/play")
async def movie_part_play(
    request: Request, part_id: int, profile: Optional[str] = None
):
    """Lance le lecteur pour une partie d'un film multi-parties."""
    with session_scope(get_session) as session:
        part = session.get(MoviePartModel, part_id)
        if not part:
            return Response(status_code=404)
        file_path = part.file_path or part.symlink_path
        symlink_path = part.symlink_path

    resolved = _resolve_video_path(file_path)
    if not resolved:
        return HTMLResponse(
            _error_html("Fichier vidéo introuvable", "movie-parts", part_id)
        )

    pid, _, pname = _launch_player(
        resolved, profile_name=profile, symlink_path=symlink_path
    )
    return _playing_response(pid, "movie-parts", part_id, pname)


@router.post("/movie-versions/{version_id}/play")
async def movie_version_play(
    request: Request, version_id: int, profile: Optional[str] = None
):
    """Lance le lecteur pour une version supplémentaire d'un film."""
    with session_scope(get_session) as session:
        version = session.get(MovieVersionModel, version_id)
        if not version:
            return Response(status_code=404)
        file_path = version.file_path or version.symlink_path
        symlink_path = version.symlink_path

    resolved = _resolve_video_path(file_path)
    if not resolved:
        return HTMLResponse(
            _error_html("Fichier vidéo introuvable", "movie-versions", version_id)
        )

    pid, _, pname = _launch_player(
        resolved, profile_name=profile, symlink_path=symlink_path
    )
    return _playing_response(pid, "movie-versions", version_id, pname)


@router.post("/episodes/{episode_id}/play")
async def episode_play(
    request: Request,
    episode_id: int,
    profile: Optional[str] = None,
    resume: int = 1,
):
    """Lance le lecteur pour visionner un épisode (avec reprise si resume=1)."""
    viewer = get_current_viewer(request)
    start_seconds = 0
    with session_scope(get_session) as session:
        episode = session.get(EpisodeModel, episode_id)
        if not episode:
            return Response(status_code=404)
        file_path = episode.file_path
        symlink_path = episode.symlink_path
        series = (
            session.get(SeriesModel, episode.series_id) if episode.series_id else None
        )
        ep_code = f"S{episode.season_number:02d}E{episode.episode_number:02d}"
        ep_title = (
            f"{series.title} — {ep_code}" if series else f"{ep_code} — {episode.title}"
        )
        if resume:
            st = viewer_state.get_state(session, viewer, "episode", episode_id)
            start_seconds = st.position_seconds or 0
        next_ep = find_next_episode(session, episode)
        next_ep_id = next_ep.id if next_ep else None
        next_ep_code = (
            f"S{next_ep.season_number:02d}E{next_ep.episode_number:02d}"
            if next_ep
            else None
        )
        next_ep_title = (next_ep.title or "") if next_ep else None

    resolved = _resolve_video_path(file_path)
    if not resolved:
        return HTMLResponse(
            _error_html("Fichier vidéo introuvable", "episodes", episode_id)
        )

    ctx = _PlaybackContext(
        viewer_name=viewer,
        entity_type="episode",
        entity_id=episode_id,
        title=ep_title,
        next_episode_id=next_ep_id,
        next_episode_code=next_ep_code,
        next_episode_title=next_ep_title,
    )
    pid, _, pname = _call_launch_player(
        resolved,
        profile_name=profile,
        symlink_path=symlink_path,
        start_seconds=start_seconds,
        ctx=ctx,
    )
    return _playing_response(pid, "episodes", episode_id, pname)


@router.post("/series/{series_id}/play")
async def series_play(
    request: Request,
    series_id: int,
    profile: Optional[str] = None,
    resume: int = 1,
):
    """Lance l'épisode en cours de reprise, sinon le prochain non vu, sinon S01E01."""
    viewer = get_current_viewer(request)
    start_seconds = 0
    with session_scope(get_session) as session:
        series = session.get(SeriesModel, series_id)
        if not series:
            return Response(status_code=404)

        exec_result = session.exec(
            select(EpisodeModel)
            .where(
                EpisodeModel.series_id == series_id,
                EpisodeModel.file_path.is_not(None),  # type: ignore[union-attr]
            )
            .order_by(EpisodeModel.season_number, EpisodeModel.episode_number)
        )
        episodes = list(exec_result.all())
        episode: Optional[EpisodeModel] = None
        if episodes:
            progress = viewer_state.get_series_progress(
                session, viewer, series_id, episodes
            )
            if resume and progress.resume_episode is not None:
                episode = progress.resume_episode
                start_seconds = progress.resume_position_seconds
            elif progress.next_episode is not None:
                episode = progress.next_episode
            else:
                episode = episodes[0]
        else:
            # Repli compatible avec les tests qui mockent uniquement `.first()`
            episode = exec_result.first()

        if not episode:
            return HTMLResponse(
                _error_html(
                    "Aucun épisode avec fichier disponible", "series", series_id
                )
            )
        file_path = episode.file_path
        symlink_path = episode.symlink_path
        episode_id = episode.id
        ep_code = (
            f"S{episode.season_number:02d}E{episode.episode_number:02d}"
            if isinstance(getattr(episode, "season_number", None), int)
            and isinstance(getattr(episode, "episode_number", None), int)
            else ""
        )
        ep_title = (
            f"{series.title} — {ep_code}".strip(" —")
            if ep_code
            else str(getattr(series, "title", "Série"))
        )
        next_ep = find_next_episode(session, episode)
        next_ep_id = next_ep.id if next_ep else None
        next_ep_code = (
            f"S{next_ep.season_number:02d}E{next_ep.episode_number:02d}"
            if next_ep
            else None
        )
        next_ep_title = (next_ep.title or "") if next_ep else None

    resolved = _resolve_video_path(file_path)
    if not resolved:
        return HTMLResponse(
            _error_html("Fichier vidéo introuvable", "series", series_id)
        )

    ctx = (
        _PlaybackContext(
            viewer_name=viewer,
            entity_type="episode",
            entity_id=episode_id,
            title=ep_title,
            next_episode_id=next_ep_id,
            next_episode_code=next_ep_code,
            next_episode_title=next_ep_title,
        )
        if isinstance(episode_id, int)
        else None
    )
    pid, _, pname = _call_launch_player(
        resolved,
        profile_name=profile,
        symlink_path=symlink_path,
        start_seconds=start_seconds,
        ctx=ctx,
    )
    return _playing_response(pid, "series", series_id, pname)


@router.post("/playback/position")
async def save_playback_position_route(
    request: Request,
    entity_type: str = Form(...),
    entity_id: int = Form(...),
    position_seconds: int = Form(...),
    duration_seconds: Optional[int] = Form(None),
):
    """Enregistre manuellement une position de lecture pour le spectateur actif."""
    if entity_type not in ("movie", "episode"):
        return Response(status_code=400)
    viewer = get_current_viewer(request)
    with session_scope(get_session) as session:
        state = viewer_state.save_playback_position(
            session,
            viewer,
            entity_type,
            entity_id,
            position_seconds=position_seconds,
            duration_seconds=duration_seconds,
        )
        pos = state.position_seconds
    label = (
        f"Position enregistrée ({viewer_state.format_timestamp(pos)})"
        if pos >= viewer_state.MIN_RESUME_SECONDS
        else "Marqué comme terminé"
    )
    return HTMLResponse(f'<span class="resume-saved-msg">{html.escape(label)}</span>')


@router.post("/playback/clear")
async def clear_playback_position_route(
    request: Request,
    entity_type: str = Form(...),
    entity_id: int = Form(...),
):
    """Efface la position de reprise (ou masque une série « À suivre ») pour le spectateur actif."""
    if entity_type not in ("movie", "episode", "series"):
        return Response(status_code=400)
    viewer = get_current_viewer(request)
    with session_scope(get_session) as session:
        viewer_state.clear_playback_position(session, viewer, entity_type, entity_id)
    return HTMLResponse("", headers={"HX-Trigger": "playbackEnded"})


def _entity_video_file(entity_type: str, entity_id: int) -> Path | None:
    """Fichier physique d'un film, d'une partie, d'un épisode ou du premier
    épisode d'une série (mêmes règles que les routes de lecture)."""
    with session_scope(get_session) as session:
        if entity_type == "movies":
            movie = session.get(MovieModel, entity_id)
            if not movie:
                return None
            resolved = _resolve_video_path(movie.file_path)
            if not resolved:
                file_info = _find_movie_file(movie.title, movie.year)
                if file_info:
                    resolved = _resolve_video_path(
                        file_info.get("storage_path") or file_info.get("symlink_path")
                    )
            return resolved
        if entity_type == "movie-parts":
            part = session.get(MoviePartModel, entity_id)
            return (
                _resolve_video_path(part.file_path or part.symlink_path)
                if part
                else None
            )
        if entity_type == "movie-versions":
            version = session.get(MovieVersionModel, entity_id)
            return (
                _resolve_video_path(version.file_path or version.symlink_path)
                if version
                else None
            )
        if entity_type == "episodes":
            episode = session.get(EpisodeModel, entity_id)
            return _resolve_video_path(episode.file_path) if episode else None
        if entity_type == "series":
            episode = session.exec(
                select(EpisodeModel)
                .where(
                    EpisodeModel.series_id == entity_id,
                    EpisodeModel.file_path.is_not(None),  # type: ignore[union-attr]
                )
                .order_by(EpisodeModel.season_number, EpisodeModel.episode_number)
            ).first()
            return _resolve_video_path(episode.file_path) if episode else None
        return None


@router.get("/{entity_type}/{entity_id}/stream")
async def stream_video(entity_type: str, entity_id: int):
    """Diffuse le fichier vidéo tel quel (sans conversion) pour une lecture
    sur le téléphone dans VLC. Les requêtes partielles (Range) sont gérées
    par FileResponse : avance et retour rapides sans tout télécharger.
    Réservé au réseau local : seul Jellyfin est exposé par le partage Funnel.
    """
    path = _entity_video_file(entity_type, entity_id)
    if not path:
        return Response(status_code=404)
    media_type = mimetypes.guess_type(path.name)[0] or "video/x-matroska"
    return FileResponse(path, media_type=media_type)
