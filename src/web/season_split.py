"""Redécoupage d'une saison lancé depuis l'écran Import (tâche de fond)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from loguru import logger

from src.core.ports.api_clients import SearchResult
from src.services.anomaly_detector import ExcessEpisodeGroup
from src.services.split_apply import (
    discard_merges,
    record_remaps,
    run_merges,
    validate_season,
)
from src.services.split_merger import MergeError

from .routes.transfer import mark_batch_stale


@dataclass
class SplitProgress:
    """
    Avancement d'une fusion ; ``message`` porte le résultat une fois terminée.

    Pas de pourcentage : lire la taille d'un fichier en cours d'écriture sur le
    NAS attend la fin de l'écriture et gèlerait l'interface.
    """

    label: str
    total: int
    complete: bool = False
    message: str = ""


async def run_split(app_state, container, group: ExcessEpisodeGroup, progress) -> None:
    """Fusionne, renumérote et valide la saison ; ne lève jamais."""
    workflow = getattr(app_state, "workflow_progress", None)
    recorded = False
    try:
        merged = await asyncio.to_thread(run_merges, group.split, group.season_number)
        pending_repo = container.pending_validation_repository()
        try:
            record_remaps(
                pending_repo._session,
                group.tvdb_id,
                group.season_number,
                group.split,
                merged,
            )
        except Exception:
            pending_repo._session.rollback()
            discard_merges(merged)
            raise
        recorded = True
        validated, failed = await validate_season(
            group.split,
            merged,
            SearchResult(
                id=str(group.tvdb_id),
                title=group.series_title,
                year=group.series_year,
                score=100.0,
                source="tvdb",
            ),
            container.validation_service(),
            pending_repo,
            container.video_file_repository(),
            container.media_info_extractor(),
        )
        # Seulement maintenant : c'est ce groupe qui bloque le rangement.
        if workflow is not None:
            workflow.anomaly_groups = [
                g for g in workflow.anomaly_groups if g is not group
            ]
        progress.message = (
            f"{progress.label} : fusion terminée, {validated} épisode(s) renuméroté(s)."
        )
        if failed:
            progress.message += f" Restés en attente : {', '.join(failed)}."
    except MergeError as exc:
        progress.message = (
            f"{progress.label} : fusion abandonnée, {exc}. Rien n'a changé."
        )
    except Exception as exc:
        logger.exception("Redécoupage échoué : {}", exc)
        progress.message = (
            f"{progress.label} : le redécoupage a échoué ({exc}). "
            "Relance un scan avant de ranger cette saison."
        )
        if recorded and workflow is not None:
            # File et numéros en base ne concordent peut-être plus : aucun
            # rangement d'épisode avant un nouveau scan.
            workflow.error = progress.message
    finally:
        mark_batch_stale(app_state)
        progress.complete = True
