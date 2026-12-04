"""Orchestration du partage Jellyfin : préparation, démontage, surveillance."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path

from loguru import logger
from sqlmodel import Session

from src.adapters.api.jellyfin_client import JellyfinClient
from src.adapters.funnel import FunnelController
from src.infrastructure.persistence.models import (
    MovieModel,
    SeriesModel,
    ShareSessionModel,
)
from src.infrastructure.persistence.repositories.share_session_repository import (
    ShareSessionRepository,
)
from src.services.share.builder import JellyfinShareBuilder
from src.services.share.exceptions import ShareConflict, ShareError

LIB_FILMS = "Partage Films"
LIB_SERIES = "Partage Séries"

# Verrou asynchrone partagé (processus unique uvicorn --workers 1) pour sérialiser
# start_share / stop_share / run_monitor_tick sans course sur Partage/ ni Funnel.
_SHARE_LOCK = asyncio.Lock()


class ShareService:
    """Orchestre le partage éphémère : démarrage, arrêt, surveillance idle/plafond."""

    def __init__(
        self,
        *,
        session: Session,
        partage_dir: Path | str,
        jellyfin_client: JellyfinClient,
        funnel: FunnelController,
        idle_timeout: timedelta = timedelta(minutes=30),
        hard_cap: timedelta = timedelta(hours=6),
        scan_poll_interval: float = 3.0,
        scan_max_attempts: int = 40,
    ) -> None:
        self._session = session
        self._partage_dir = Path(partage_dir)
        self._jellyfin = jellyfin_client
        self._funnel = funnel
        self._idle_timeout = idle_timeout
        self._hard_cap = hard_cap
        self._scan_poll_interval = scan_poll_interval
        self._scan_max_attempts = scan_max_attempts
        self._repo = ShareSessionRepository(session)
        self._builder = JellyfinShareBuilder(session, partage_dir)

    def close(self) -> None:
        """Ferme proprement la session SQLModel détenue par le service."""
        if self._session is not None:
            self._session.close()

    def get_active_share(self) -> ShareSessionModel | None:
        """Retourne le partage actif, ou None si aucun."""
        return self._repo.get_active()

    async def start_share(
        self, media_type: str, media_id: int, replace: bool = False
    ) -> ShareSessionModel:
        """Démarre un partage pour le média indiqué (sérialisé via _SHARE_LOCK)."""
        async with _SHARE_LOCK:
            return await self._start_share_locked(media_type, media_id, replace=replace)

    async def _start_share_locked(
        self, media_type: str, media_id: int, replace: bool = False
    ) -> ShareSessionModel:
        """Corps interne de start_share exécuté sous _SHARE_LOCK."""
        active = self._repo.get_active()
        if active is not None:
            if not replace:
                raise ShareConflict(active)
            await self._teardown(active)

        self._builder.clear()
        try:
            if media_type == "movie":
                movie = self._session.get(MovieModel, media_id)
                if movie is None:
                    raise ShareError(f"Film introuvable : {media_id}")
                title = movie.title
                folder = self._builder.populate_movie(media_id)
                library = LIB_FILMS
            elif media_type == "series":
                series = self._session.get(SeriesModel, media_id)
                if series is None:
                    raise ShareError(f"Série introuvable : {media_id}")
                title = series.title
                folder = self._builder.populate_series(media_id)
                library = LIB_SERIES
            else:
                raise ShareError(f"Type de média inconnu : {media_type}")
            await self._jellyfin.scan_libraries()
            indexed = await self._await_indexed(library)
        except ShareError:
            self._builder.clear()
            raise
        except Exception as exc:  # erreur réseau Jellyfin, etc. → message propre
            self._builder.clear()
            raise ShareError(
                f"Échec de la préparation du partage Jellyfin : {exc}"
            ) from exc

        if not indexed:
            self._builder.clear()
            raise ShareError(
                "Jellyfin n'a pas indexé le partage dans le délai imparti ; réessaie."
            )

        if not self._funnel.enable():
            self._builder.clear()
            raise ShareError("Le Funnel n'a pas pu être activé")

        return self._repo.start(
            media_type=media_type, media_id=media_id, title=title, folder_name=folder
        )

    async def _await_indexed(self, library: str) -> bool:
        """Attend que Jellyfin ait indexé le contenu fraîchement peuplé.

        Le scan Jellyfin est asynchrone : on interroge le nombre d'items de la
        bibliothèque jusqu'à ce qu'il devienne non nul, ou expiration du délai
        (``scan_max_attempts`` × ``scan_poll_interval``).
        """
        for attempt in range(self._scan_max_attempts):
            if await self._jellyfin.library_item_count(library) > 0:
                return True
            if attempt < self._scan_max_attempts - 1:
                await asyncio.sleep(self._scan_poll_interval)
        return False

    async def stop_share(self) -> None:
        """Arrête le partage actif (sérialisé via _SHARE_LOCK)."""
        async with _SHARE_LOCK:
            active = self._repo.get_active()
            if active is None:
                self._funnel.disable()
                return
            await self._teardown(active)

    async def _teardown(self, active: ShareSessionModel) -> None:
        """Démonte le partage : coupe le Funnel, vide le dossier, désactive en base,
        puis rafraîchit Jellyfin.

        La désactivation en base précède le rafraîchissement Jellyfin (best-effort) :
        un Jellyfin injoignable ne doit pas laisser un partage « fantôme » actif en
        base (bandeau bloqué). Le contenu physique est déjà retiré par ``clear()``.
        """
        self._funnel.disable()
        self._builder.clear()
        self._repo.deactivate(active)
        try:
            await self._jellyfin.scan_libraries()  # dé-indexe le contenu retiré
        except Exception as exc:  # démontage déjà effectif ; Jellyfin best-effort
            logger.warning("Rafraîchissement Jellyfin après démontage échoué : {}", exc)

    async def run_monitor_tick(self, now: datetime) -> str | None:
        """Surveillance périodique appelée par le planificateur (sérialisée via _SHARE_LOCK)."""
        async with _SHARE_LOCK:
            active = self._repo.get_active()
            if active is None:
                return None

            if now - active.started_at >= self._hard_cap:
                await self._teardown(active)
                return "hard_cap"

            sessions = await self._jellyfin.get_active_sessions()
            if self._is_shared_playing(sessions):
                self._repo.touch_played(active, now)
                return None

            last = active.last_played_at or active.started_at
            if now - last >= self._idle_timeout:
                await self._teardown(active)
                return "idle"

            return None

    async def reconcile_on_startup(self) -> None:
        """Réconciliation au démarrage : si le Funnel est allumé sans partage actif,
        on le coupe pour éviter un tunnel ouvert orphelin."""
        if self._repo.get_active() is None and self._funnel.is_on():
            self._funnel.disable()

    def _is_shared_playing(self, sessions: list[dict]) -> bool:
        """Retourne True si une session lit un fichier du partage éphémère.

        La détection se fait par présence du segment ``/<Partage>/Films/`` ou
        ``/<Partage>/Series/`` dans le chemin remonté par Jellyfin, plutôt que par
        le préfixe absolu : Jellyfin tourne en conteneur Docker et peut remonter un
        chemin dont le préfixe de montage diffère de l'hôte.
        """
        share_root = self._partage_dir.name
        markers = (f"/{share_root}/Films/", f"/{share_root}/Series/")
        for sess in sessions:
            item = sess.get("NowPlayingItem") or {}
            path = item.get("Path") or ""
            if any(marker in path for marker in markers):
                return True
        return False
