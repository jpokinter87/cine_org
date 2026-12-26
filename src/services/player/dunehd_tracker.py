"""Suivi léger d'une lecture DuneHD active pour sauvegarder la position en base."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Optional

from loguru import logger

from src.infrastructure.persistence.database import session_scope
from src.services import viewer_state
from src.services.player.dunehd_player import DuneHDPlayer, DuneHDStatus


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
            self.active_session = None
            return False

        self._consecutive_idle = 0

        # Si le firmware a ignoré `position=` au lancement, appliquer un seek de repli
        if sess.pending_seek_seconds >= viewer_state.MIN_RESUME_SECONDS:
            target = sess.pending_seek_seconds
            sess.pending_seek_seconds = 0
            if status.position_seconds < max(15, target - 15):
                player.seek(target)
                return True

        if status.position_seconds > 0:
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
