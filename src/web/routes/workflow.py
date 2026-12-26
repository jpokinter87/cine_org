"""
Workflow de traitement des vidéos (scan → matching → auto-validation).

Lancé depuis l'écran Import (« Rescanner »), avec suivi de progression en
temps réel via SSE et actions sur les cas particuliers TVDB. L'ancienne page
Traitement redirige vers /import.
"""

import asyncio
import html
import json
import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse
from starlette.responses import RedirectResponse, StreamingResponse

from sqlmodel import delete, select

from ...core.entities.video import ValidationStatus
from ...core.value_objects.parsed_info import MediaType
from ...infrastructure.persistence.models import (
    PendingValidationModel,
    SeasonOverrideModel,
    VideoFileModel,
)
from ...core.ports.api_clients import SearchResult
from ...services.anomaly_detector import AnomalyDetector, ExcessEpisodeGroup
from ...services.episode_remap import drop_stale_remaps
from ...services.workflow.pending_factory import create_pending_validation
from ...utils.helpers import parse_candidates
from .transfer import busy_message, mark_batch_stale

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workflow")


class WorkflowProgress:
    """État de progression partagé entre le workflow et le SSE."""

    def __init__(self) -> None:
        self.step: str = ""
        self.step_number: int = 0
        self.total_steps: int = 4
        self.current: int = 0
        self.total: int = 0
        self.filename: str = ""
        self.message: str = ""
        self.complete: bool = False
        self.error: Optional[str] = None
        # Résultats finaux
        self.scanned: int = 0
        self.undersized_ignored: int = 0
        # Scan incrémental : entrées de la file conservées / retirées
        self.kept: int = 0
        self.removed: int = 0
        self.auto_validated: int = 0
        self.pending_remaining: int = 0
        # Noms de fichiers par catégorie (pour tooltips)
        self.scanned_files: list[str] = []
        self.auto_validated_files: list[str] = []
        self.pending_files: list[str] = []
        self.undersized_files: list[str] = []
        # Téléchargements inachevés écartés au scan : « nom — motif »
        self.incomplete_files: list[str] = []
        # Groupes (serie, saison) avec episodes au-dela du canon TVDB
        self.anomaly_groups: list[ExcessEpisodeGroup] = []
        # Heure de fin du scan (affichée par l'écran Import)
        self.finished_at: Optional[datetime] = None


async def _run_web_workflow(
    container,
    filter_type: str,
    progress: WorkflowProgress,
) -> None:
    """
    Exécute le workflow web (scan → matching → auto-validation).

    Réutilise les services individuels du container sans passer
    par WorkflowService.execute() qui est couplé à Rich/Confirm.
    """
    try:
        # Convertir le filtre textuel en MediaType pour le scanner
        scan_media_type: Optional[MediaType] = None
        if filter_type == "movies":
            scan_media_type = MediaType.MOVIE
        elif filter_type == "series":
            scan_media_type = MediaType.SERIES

        # Initialiser les services
        scanner = container.scanner_service()
        validation_service = container.validation_service()
        matcher = container.matcher_service()
        tmdb_client = container.tmdb_client()
        tvdb_client = container.tvdb_client()
        pending_repo = container.pending_validation_repository()
        video_file_repo = container.video_file_repository()

        # ── Étape 1/4 : Scan des téléchargements ──
        progress.step = "Scan"
        progress.step_number = 1
        progress.message = "Scan des téléchargements…"
        await asyncio.sleep(0.1)

        # Fichier fusionné disparu : les numéros retenus pour sa saison ne valent
        # plus, ses fichiers repassent en attente.
        stale_paths = await asyncio.to_thread(drop_stale_remaps, pending_repo._session)
        if stale_paths:
            for entry in validation_service.list_validated():
                if entry.video_file and str(entry.video_file.path) in stale_paths:
                    validation_service.reset_to_pending(entry)

        # Exécuter le scan dans un thread pour libérer l'event loop
        # (mediainfo ouvre chaque fichier — lent sur NAS réseau)
        def _collect_scan():
            results = []
            for result in scanner.scan_downloads(media_type=scan_media_type):
                progress.filename = result.video_file.filename
                progress.message = f"Scan : {result.video_file.filename}"
                results.append(result)
                progress.current = len(results)
            return results

        scan_results = await asyncio.to_thread(_collect_scan)

        # Compter les undersized ignorés (pas de Confirm en web)
        def _collect_undersized():
            return list(scanner.scan_undersized_files(media_type=scan_media_type))

        undersized_filtered = await asyncio.to_thread(_collect_undersized)
        progress.undersized_ignored = len(undersized_filtered)
        progress.undersized_files = [r.video_file.filename for r in undersized_filtered]
        progress.incomplete_files = [
            f"{path.name} — {reason}" for path, reason in scanner.incomplete_files
        ]

        # ── Étape 2/4 : Comparaison avec la file ──
        # La file n'est plus vidée : un fichier déjà en file garde son statut
        # et le choix fait (même non rangé) ; seuls les nouveaux sont analysés.
        progress.step = "Comparaison"
        progress.step_number = 2
        progress.message = "Comparaison avec la file d'attente…"
        existing = (
            validation_service.list_pending() + validation_service.list_validated()
        )
        kept, scan_results = _split_queue(
            existing, scan_results, prune=scan_media_type is None
        )
        if scan_media_type is None:
            progress.removed = _prune_queue(pending_repo._session, kept)
        progress.kept = len(kept)

        progress.total = len(scan_results)
        progress.message = f"{len(scan_results)} nouveau(x) fichier(s)"
        await asyncio.sleep(0.2)

        # ── Étape 3/4 : Matching avec les APIs ──
        progress.step = "Matching"
        progress.step_number = 3
        progress.current = 0
        progress.total = len(scan_results)
        progress.message = "Matching avec les APIs…"
        await asyncio.sleep(0.1)

        created_video_file_ids: list[str] = []

        # Cache mémoire pour éviter les recherches API redondantes
        # quand plusieurs épisodes/saisons de la même série sont dans le batch
        series_cache: dict[tuple[str, int | None], list] = {}

        for i, result in enumerate(scan_results):
            progress.current = i + 1
            progress.filename = result.video_file.filename
            progress.message = f"Matching : {result.video_file.filename}"

            # Rechercher les candidats via API
            video_file, pending = await create_pending_validation(
                result,
                matcher,
                tmdb_client,
                tvdb_client,
                series_cache=series_cache,
                session=pending_repo._session,
            )

            # Sauvegarder
            saved_vf = video_file_repo.save(video_file)
            if saved_vf.id:
                created_video_file_ids.append(saved_vf.id)
                progress.scanned_files.append(result.video_file.filename)
            pending.video_file = saved_vf
            pending_repo.save(pending)

            # Laisser respirer l'event loop
            if i % 3 == 0:
                await asyncio.sleep(0)

        # Compteur scanned = nombre réel de fichiers sauvegardés en DB
        progress.scanned = len(created_video_file_ids)
        progress.message = f"{progress.scanned} fichier(s) matchés"
        await asyncio.sleep(0.2)

        # ── Étape 4/4 : Auto-validation ──
        progress.step = "Auto-validation"
        progress.step_number = 4
        progress.message = "Auto-validation en cours…"

        # Homonymes et décalages de saison : évalués sur toute la file en
        # attente (anciens compris) ; validation automatique des seuls nouveaux.
        pending_list = validation_service.list_pending()
        new_vf_ids = set(created_video_file_ids)
        new_pendings = [
            p for p in pending_list if p.video_file and p.video_file.id in new_vf_ids
        ]
        progress.current = 0
        progress.total = len(new_pendings)

        # Fichiers d'un même titre dont l'auto-validation éclaterait la série
        # sur deux fiches homonymes : laissés en validation manuelle.
        ambiguous_ids = validation_service.collect_ambiguous_ids(
            pending_list + validation_service.list_validated()
        )
        if ambiguous_ids:
            logger.info(
                "Séries homonymes détectées : %d fichier(s) concerné(s)",
                len(ambiguous_ids),
            )

        # Arcs livres en cours separes (S01/S02/S03) alors que le fournisseur
        # les range dans une saison a numerotation continue : realignement
        # propose, jamais applique seul.
        season_remaps = await validation_service.collect_season_remap_ids(pending_list)
        if season_remaps:
            logger.info(
                "Decalage de saison detecte : %d fichier(s) laisse(s) en validation manuelle",
                len(season_remaps),
            )
            for remap in season_remaps.values():
                logger.info("  proposition : %s", remap.label)

        # Saisons ayant plus de fichiers que TVDB n'a d'épisodes. Détectées avant
        # la validation automatique : si un épisode est en deux parties, tous les
        # numéros suivants sont décalés. Ne bloque jamais le workflow.
        try:
            detector = AnomalyDetector(
                session=pending_repo._session,
                tvdb_client=tvdb_client,
                pending_repo=validation_service,
            )
            progress.anomaly_groups = await detector.find_excess_episode_groups(
                pendings=pending_list, validated=validation_service.list_validated()
            )
        except Exception as exc:
            logger.warning("Détection anomalies échouée : %s", exc)
            progress.anomaly_groups = []

        excess_ids: set[str] = set()
        for group in progress.anomaly_groups:
            logger.info("Découpage différent de TVDB : %s", group.summary)
            excess_ids |= group.season_pending_ids
            for entry in group.season_pendings:
                if entry.auto_validated:
                    validation_service.reset_to_pending(entry)

        manual_only = ambiguous_ids | set(season_remaps) | excess_ids

        auto_count = 0
        for i, pend in enumerate(new_pendings):
            progress.current = i + 1
            progress.filename = pend.video_file.filename if pend.video_file else ""

            fname = pend.video_file.filename if pend.video_file else "?"
            if pend.id not in manual_only:
                result = await validation_service.process_auto_validation(pend)
                if result.auto_validated:
                    auto_count += 1
                    progress.auto_validated_files.append(fname)
            progress.message = f"Auto-validation : {auto_count} validé(s)"

            if i % 5 == 0:
                await asyncio.sleep(0)

        progress.auto_validated = auto_count

        # Nouveaux fichiers restés à arbitrer (PENDING uniquement)
        remaining = [
            p
            for p in validation_service.list_pending()
            if p.validation_status == ValidationStatus.PENDING
            and p.video_file
            and p.video_file.id in new_vf_ids
        ]
        progress.pending_remaining = len(remaining)
        progress.pending_files = [
            p.video_file.filename for p in remaining if p.video_file
        ]

        # Vérification de cohérence des compteurs
        if progress.scanned != progress.auto_validated + progress.pending_remaining:
            logger.warning(
                "Décalage compteurs: scanned=%d, auto=%d, pending=%d",
                progress.scanned,
                progress.auto_validated,
                progress.pending_remaining,
            )

        progress.message = "Traitement terminé"
        progress.complete = True

    except Exception as e:
        logger.exception("Erreur lors du workflow web: %s", e)
        progress.error = str(e)
        progress.complete = True


def _split_queue(existing: list, scan_results: list, prune: bool) -> tuple[list, list]:
    """
    Compare la file d'attente au résultat du scan, par chemin de fichier.

    Args:
        existing: Entrées PENDING et VALIDATED de la file.
        scan_results: Fichiers trouvés par le scan.
        prune: True pour un scan complet : une entrée dont le fichier n'a pas
            été trouvé n'est pas conservée. False (scan filtré) : tout est
            conservé, le scan ne voyant pas les fichiers de l'autre type.

    Returns:
        (entrées conservées, résultats de scan nouveaux à analyser)
    """
    scanned = {str(r.video_file.path): r.video_file.size_bytes for r in scan_results}

    def _unchanged(pending) -> bool:
        path = str(pending.video_file.path)
        if path not in scanned:
            return False
        # Autre taille au même chemin : fichier remplacé, à réanalyser
        known, found = pending.video_file.size_bytes, scanned[path]
        return not known or not found or known == found

    kept = [p for p in existing if p.video_file and (not prune or _unchanged(p))]
    kept_paths = {str(p.video_file.path) for p in kept}
    new_results = [r for r in scan_results if str(r.video_file.path) not in kept_paths]
    return kept, new_results


def _prune_queue(session, kept: list) -> int:
    """
    Retire de la file tout ce qui n'est pas conservé (fichiers disparus,
    fichiers ignorés, qui seront réanalysés s'ils sont encore là).

    Returns:
        Nombre d'entrées retirées.
    """
    kept_ids = [int(p.id) for p in kept]
    kept_vf_ids = [int(p.video_file.id) for p in kept if p.video_file.id]
    stale = session.exec(
        select(PendingValidationModel).where(PendingValidationModel.id.not_in(kept_ids))
    ).all()
    session.exec(
        delete(PendingValidationModel).where(PendingValidationModel.id.not_in(kept_ids))
    )
    # Seulement les fichiers des entrées retirées : la table sert aussi à l'import
    stale_vf_ids = {p.video_file_id for p in stale} - set(kept_vf_ids)
    session.exec(delete(VideoFileModel).where(VideoFileModel.id.in_(stale_vf_ids)))
    session.commit()
    return len(stale)


# ═══════════════════════════════════════
# Routes
# ═══════════════════════════════════════


@router.get("/")
async def workflow_index():
    """Ancienne page Traitement : remplacée par l'écran Import."""
    return RedirectResponse(url="/import", status_code=303)


async def _run_then_refresh(app_state, container, filter_type, progress) -> None:
    """Lance le workflow, note l'heure de fin et marque le lot préparé périmé."""
    try:
        await _run_web_workflow(container, filter_type, progress)
    finally:
        progress.finished_at = datetime.now()
        mark_batch_stale(app_state)


def start_workflow(app_state, container, filter_type: str = "all") -> WorkflowProgress:
    """Lance le workflow en arrière-plan (l'appelant vérifie qu'aucun ne tourne)."""
    progress = WorkflowProgress()
    app_state.workflow_progress = progress
    app_state.workflow_task = asyncio.create_task(
        _run_then_refresh(app_state, container, filter_type, progress)
    )
    return progress


@router.get("/progress")
async def workflow_progress_sse(request: Request):
    """SSE endpoint pour le suivi de progression."""
    progress = getattr(request.app.state, "workflow_progress", None)

    async def event_stream():
        if progress is None:
            yield 'event: error\ndata: {"message": "Aucun traitement en cours"}\n\n'
            return

        last_sent = ""
        while not progress.complete:
            if await request.is_disconnected():
                return
            # Construire les données de progression via json.dumps (échappe \r, \t, contrôles)
            data = json.dumps(
                {
                    "step": progress.step,
                    "step_number": progress.step_number,
                    "total_steps": progress.total_steps,
                    "current": progress.current,
                    "total": progress.total,
                    "filename": progress.filename,
                    "message": progress.message,
                },
                ensure_ascii=False,
            )

            # N'envoyer que si les données ont changé
            if data != last_sent:
                yield f"event: progress\ndata: {data}\n\n"
                last_sent = data

            await asyncio.sleep(0.4)

        # Envoyer le résultat final
        if progress.error:
            err_data = json.dumps({"message": progress.error}, ensure_ascii=False)
            yield f"event: error\ndata: {err_data}\n\n"
        else:
            complete_data = json.dumps(
                {
                    "scanned": progress.scanned,
                    "auto_validated": progress.auto_validated,
                    "pending_remaining": progress.pending_remaining,
                    "undersized_ignored": progress.undersized_ignored,
                    "kept": progress.kept,
                    "removed": progress.removed,
                    "scanned_files": progress.scanned_files,
                    "auto_validated_files": progress.auto_validated_files,
                    "pending_files": progress.pending_files,
                    "undersized_files": progress.undersized_files,
                    "incomplete_files": progress.incomplete_files,
                    "anomaly_groups": [
                        {
                            "tvdb_id": g.tvdb_id,
                            "series_title": g.series_title,
                            "series_year": g.series_year,
                            "season_number": g.season_number,
                            "tvdb_count": g.tvdb_count,
                            "pending_count": len(g.pendings),
                            "episode_numbers": g.episode_numbers,
                            "validated_seasons_count": g.validated_seasons_count,
                        }
                        for g in progress.anomaly_groups
                    ],
                },
                ensure_ascii=False,
            )
            yield f"event: complete\ndata: {complete_data}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _escape_json(s: str) -> str:
    """Échappe une chaîne pour inclusion dans du JSON."""
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


# ═══════════════════════════════════════
# Routes d'action sur les anomalies de decoupage (phase 42-01)
# ═══════════════════════════════════════


def _pop_anomaly_group(
    request: Request, tvdb_id: int, season: int
) -> Optional[ExcessEpisodeGroup]:
    """Retire un groupe d'anomalies de l'etat workflow et le retourne."""
    progress = getattr(request.app.state, "workflow_progress", None)
    if progress is None:
        return None
    remaining: list[ExcessEpisodeGroup] = []
    found: Optional[ExcessEpisodeGroup] = None
    for group in progress.anomaly_groups:
        if found is None and group.tvdb_id == tvdb_id and group.season_number == season:
            found = group
        else:
            remaining.append(group)
    progress.anomaly_groups = remaining
    return found


def _upsert_season_override(
    session, tvdb_id: int, season: int, episode_count: int
) -> None:
    """Cree ou met a jour l'override (tvdb_id, season) avec max(existing, new)."""
    existing = session.exec(
        select(SeasonOverrideModel).where(
            SeasonOverrideModel.tvdb_id == tvdb_id,
            SeasonOverrideModel.season_number == season,
        )
    ).first()
    if existing is None:
        session.add(
            SeasonOverrideModel(
                tvdb_id=tvdb_id,
                season_number=season,
                episode_count=episode_count,
            )
        )
    elif episode_count > existing.episode_count:
        existing.episode_count = episode_count
        session.add(existing)
    session.commit()


def _busy_response(request: Request) -> Optional[HTMLResponse]:
    """Vue d'ensemble avec un message si une tâche travaille sur la file."""
    from .import_ import _render_overview

    busy = busy_message(request.app.state)
    if not busy:
        return None
    response = _render_overview(request, busy)
    response.headers["HX-Retarget"] = "#import-main"
    response.headers["HX-Reswap"] = "innerHTML"
    return response


@router.post("/anomalies/accept", response_class=HTMLResponse)
async def anomalies_accept(
    request: Request,
    tvdb_id: int = Form(...),
    season: int = Form(...),
):
    """Accepte un groupe comme decoupage alternatif : override + validations."""
    from ..deps import master_only

    if (denied := master_only(request)) is not None:
        return denied
    if busy := _busy_response(request):
        return busy
    container = request.app.state.container
    group = _pop_anomaly_group(request, tvdb_id, season)
    if group is None:
        return HTMLResponse(
            '<div class="anomaly-resolved anomaly-resolved-muted">Groupe introuvable.</div>',
            status_code=404,
        )

    validation_service = container.validation_service()
    pending_repo = container.pending_validation_repository()
    session = pending_repo._session

    episode_count = max(group.max_episode_number, group.tvdb_count)
    _upsert_season_override(session, tvdb_id, season, episode_count)

    # Fallback : quand le filtre filter_by_episode_count a elimine la serie
    # cible du set de candidats (cas The Big C S04E05+), les pendings
    # n'ont pas ce candidat. On fabrique alors un SearchResult minimal
    # depuis les infos du groupe detecte par AnomalyDetector. validate_candidate
    # l'ajoutera a pending.candidates avant de persister.
    fallback_candidate = SearchResult(
        id=str(tvdb_id),
        title=group.series_title,
        year=group.series_year,
        score=100.0,
        source="tvdb",
    )

    # Valider chaque pending avec son top candidat TVDB (ou le fallback)
    # Toute la saison, pas seulement les épisodes au-delà du canon : elle a été
    # tenue à l'écart de la validation automatique.
    pending_ids = {p.id for p in group.pendings}
    season_files = [
        p
        for p in [
            *group.pendings,
            *(p for p in group.season_pendings if p.id not in pending_ids),
        ]
        if p.validation_status == ValidationStatus.PENDING
    ]
    validated = 0
    for pending in season_files:
        candidates = parse_candidates(pending.candidates)
        match = next(
            (c for c in candidates if c.source == "tvdb" and str(c.id) == str(tvdb_id)),
            None,
        )
        if match is None:
            match = fallback_candidate
        try:
            await validation_service.validate_candidate(pending, match)
            validated += 1
        except Exception as exc:
            logger.warning("validate_candidate échec pour %s : %s", pending.id, exc)
    # Les épisodes validés ici entrent dans le lot préparé (écran Import) : après
    # la boucle, sinon le lot serait reconstruit sans les derniers
    mark_batch_stale(request.app.state)

    fragment = (
        '<div class="anomaly-resolved anomaly-resolved-success">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        'width="18" height="18"><polyline points="20 6 9 17 4 12"/></svg>'
        f"<span>{validated} épisode(s) acceptés comme découpage alternatif — "
        f"{html.escape(group.series_title)} S{season:02d}.</span>"
        "</div>"
    )
    from .import_ import render_columns

    return HTMLResponse(fragment + render_columns(request))


@router.post("/anomalies/dismiss", response_class=HTMLResponse)
async def anomalies_dismiss(
    request: Request,
    tvdb_id: int = Form(...),
    season: int = Form(...),
):
    """Ignore un groupe pour la session courante (rien ne change en base)."""
    from ..deps import master_only

    if (denied := master_only(request)) is not None:
        return denied
    _pop_anomaly_group(request, tvdb_id, season)
    # Reponse vide pour swap HTMX
    return HTMLResponse("")


@router.post("/anomalies/trash", response_class=HTMLResponse)
async def anomalies_trash(
    request: Request,
    tvdb_id: int = Form(...),
    season: int = Form(...),
):
    """Met les pendings du groupe en corbeille (statut REJECTED)."""
    from ..deps import master_only

    if (denied := master_only(request)) is not None:
        return denied
    if busy := _busy_response(request):
        return busy
    container = request.app.state.container
    group = _pop_anomaly_group(request, tvdb_id, season)
    if group is None:
        return HTMLResponse(
            '<div class="anomaly-resolved anomaly-resolved-muted">Groupe introuvable.</div>',
            status_code=404,
        )

    validation_service = container.validation_service()
    trashed = 0
    for pending in group.pendings:
        try:
            validation_service.reject_pending(pending)
            trashed += 1
        except Exception as exc:
            logger.warning("reject_pending échec pour %s : %s", pending.id, exc)
    # Certains étaient peut-être déjà prêts à ranger
    mark_batch_stale(request.app.state)

    fragment = (
        '<div class="anomaly-resolved anomaly-resolved-trash">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        'width="18" height="18"><polyline points="3 6 5 6 21 6"/>'
        '<path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>'
        "</svg>"
        f"<span>{trashed} fichier(s) mis à la corbeille — "
        f"{html.escape(group.series_title)} S{season:02d}.</span>"
        "</div>"
    )
    from .import_ import render_columns

    return HTMLResponse(fragment + render_columns(request))
