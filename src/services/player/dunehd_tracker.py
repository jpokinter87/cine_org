"""Suivi léger d'une lecture DuneHD active pour sauvegarder la position en base."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Optional

from loguru import logger

from src.infrastructure.persistence.database import session_scope
from src.services import viewer_state
from src.services.player.dunehd_player import DuneHDPlayer, DuneHDStatus
from src.services.player.track_selector import MediaTracks

# Délai de grâce au démarrage (le temps que le boîtier sorte de veille et ouvre le SMB)
STARTUP_GRACE_SECONDS = 15.0
# Durée d'affichage de la proposition « Épisode suivant » après fin naturelle d'un épisode
POST_EPISODE_TTL_SECONDS = 900.0


@dataclass
class ActiveDuneSession:
    """Session de lecture en cours sur un boîtier DuneHD."""

    profile: dict
    viewer_name: str
    entity_type: str  # "movie" | "episode"
    entity_id: int
    title: str
    pending_seek_seconds: int = 0
    last_status: Optional[DuneHDStatus] = None
    started_at: float = field(default_factory=time.monotonic)
    has_started_playing: bool = False
    logged_first_status: bool = False
    next_episode_id: Optional[int] = None
    next_episode_code: Optional[str] = None
    next_episode_title: Optional[str] = None
    reached_end: bool = False
    finished_at: Optional[float] = None
    media_tracks: Optional[MediaTracks] = None
    pending_audio_track: Optional[int] = None
    pending_subtitle_track: Optional[int] = None

    def is_in_startup_grace(self) -> bool:
        """Indique si la session est encore dans la fenêtre initiale de chargement."""
        return (
            not self.has_started_playing
            and (time.monotonic() - self.started_at) < STARTUP_GRACE_SECONDS
        )

    def can_offer_next_episode(self) -> bool:
        """Indique si l'épisode peut proposer l'enchaînement vers l'épisode suivant."""
        return (
            self.entity_type == "episode"
            and self.next_episode_id is not None
            and self.reached_end
        )

    def is_finished_banner_active(self) -> bool:
        """Indique si le bandeau « Épisode terminé — Lancer suivant ? » est actif."""
        return (
            self.finished_at is not None
            and self.next_episode_id is not None
            and (time.monotonic() - self.finished_at) < POST_EPISODE_TTL_SECONDS
        )


class DuneHDTracker:
    """Suit la lecture DuneHD courante et persiste la position dans `viewer_states`."""

    def __init__(self, poll_interval_seconds: float = 5.0) -> None:
        self.poll_interval_seconds = poll_interval_seconds
        self.active_session: Optional[ActiveDuneSession] = None
        self._task: Optional[asyncio.Task] = None
        self._consecutive_idle = 0

    def set_active_session(self, session: Optional[ActiveDuneSession]) -> None:
        self.active_session = session
        self._consecutive_idle = 0

    def start_tracking(self, session: ActiveDuneSession) -> None:
        """Enregistre la session active et démarre la boucle asyncio de suivi."""
        self.cancel_task()
        self.set_active_session(session)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._task = loop.create_task(self._poll_loop())

    def cancel_task(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    async def stop_tracking(self) -> None:
        """Arrête proprement la tâche de fond (appelé au shutdown FastAPI)."""
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.active_session = None

    def save_current_position(self) -> Optional[DuneHDStatus]:
        """Interroge le DuneHD immédiatement et persiste la position si en lecture."""
        sess = self.active_session
        if sess is None:
            return None
        player = DuneHDPlayer(sess.profile)
        status = player.get_status()
        sess.last_status = status
        if status.is_playing and status.position_seconds > 0:
            self._persist(sess, status.position_seconds, status.duration_seconds)
        return status

    def _persist(
        self, sess: ActiveDuneSession, position_seconds: int, duration_seconds: int
    ) -> None:
        try:
            with session_scope() as db:
                viewer_state.save_playback_position(
                    db,
                    sess.viewer_name,
                    sess.entity_type,
                    sess.entity_id,
                    position_seconds=position_seconds,
                    duration_seconds=duration_seconds or None,
                )
        except Exception as exc:
            logger.debug("Sauvegarde position DuneHD ignorée : {}", exc)

    def poll_once(self) -> bool:
        """Effectue un cycle de sondage synchrone. Retourne False quand la lecture est finie."""
        sess = self.active_session
        if sess is None:
            return False

        player = DuneHDPlayer(sess.profile)
        status = player.get_status()
        sess.last_status = status

        if not status.ok:
            # Erreur réseau transitoire : on garde la session quelques ticks
            self._consecutive_idle += 1
            if self._consecutive_idle >= 6:
                self.active_session = None
                return False
            return True

        if not status.is_playing:
            if sess.is_in_startup_grace():
                return True
            self._consecutive_idle += 1
            # Attendre 2 cycles hors-lecture consécutifs (évite les faux arrêts lors d'un seek)
            if self._consecutive_idle >= 2:
                if sess.can_offer_next_episode():
                    sess.finished_at = time.monotonic()
                else:
                    self.active_session = None
                return False
            return True

        sess.has_started_playing = True
        self._consecutive_idle = 0

        if not sess.logged_first_status:
            sess.logged_first_status = True
            logger.info(
                "DuneHD status actif ({}) : state={} playback={} speed={} pos={}s dur={}s audio={} sub={}",
                sess.title,
                status.player_state,
                status.playback_state,
                status.playback_speed,
                status.position_seconds,
                status.duration_seconds,
                len(status.audio_tracks),
                len(status.subtitle_tracks),
            )

        # Si le firmware a ignoré `position=` au lancement, appliquer un seek de repli
        if sess.pending_seek_seconds >= viewer_state.MIN_RESUME_SECONDS:
            target = sess.pending_seek_seconds
            sess.pending_seek_seconds = 0
            if status.position_seconds < max(15, target - 15):
                player.seek(target)
                return True

        # Appliquer une seule fois les pistes audio/sous-titres recommandées dès qu'elles sont exposées
        if sess.pending_audio_track is not None and status.audio_tracks:
            pos = sess.pending_audio_track
            sess.pending_audio_track = None
            if 0 <= pos < len(status.audio_tracks):
                dune_audio_idx = status.audio_tracks[pos].index
                if status.current_audio_track != dune_audio_idx:
                    player.set_audio_track(dune_audio_idx)

        if sess.pending_subtitle_track is not None and (
            status.subtitle_tracks or status.audio_tracks
        ):
            pos = sess.pending_subtitle_track
            sess.pending_subtitle_track = None
            if pos < 0:
                if (
                    status.current_subtitle_track is not None
                    and status.current_subtitle_track >= 0
                ):
                    player.set_subtitle_track(-1)
            elif 0 <= pos < len(status.subtitle_tracks):
                dune_sub_idx = status.subtitle_tracks[pos].index
                if status.current_subtitle_track != dune_sub_idx:
                    player.set_subtitle_track(dune_sub_idx)

        if status.position_seconds > 0:
            if (
                status.duration_seconds > 0
                and (status.position_seconds / status.duration_seconds)
                >= viewer_state.AUTO_WATCHED_RATIO
            ):
                sess.reached_end = True
            self._persist(sess, status.position_seconds, status.duration_seconds)

        return True

    async def _poll_loop(self) -> None:
        # Laisser un court délai au Dune pour charger le fichier SMB avant le 1er poll
        await asyncio.sleep(min(3.0, self.poll_interval_seconds))
        while self.active_session is not None:
            still_running = await asyncio.to_thread(self.poll_once)
            if not still_running:
                break
            await asyncio.sleep(self.poll_interval_seconds)


# Instance globale partagée par les routes de lecture et la télécommande DuneHD
dunehd_tracker = DuneHDTracker()
