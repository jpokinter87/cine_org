"""
Écran Import : un seul écran pour scanner, arbitrer et ranger.

Remplace les pages Traitement, Validation et Transfert. La colonne de gauche
liste les fichiers par statut ; la zone de droite affiche la vue d'ensemble
ou l'arbitrage d'un fichier ; la barre du bas range les fichiers prêts.
"""

import asyncio

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, Response
from loguru import logger

from src.services.credits_analyzer import missing_prerequisites
from src.utils.helpers import parse_candidates

from ..credits_check import CreditsCheck, candidate_keys, get_checks, run_check
from ..deps import require_master, templates
from ..import_state import ImportView, build_import_view
from .transfer import (
    TransferProgress,
    busy_message,
    _format_size,
    DuplicateChoice,
    _run_web_transfer,
    duplicate_info_for,
    ensure_batch_fresh,
    mark_batch_stale,
    new_group_stats,
    resolve_duplicate_in_batch,
    send_back_pending,
)
from .validation import _is_series, apply_choice, build_detail_context
from ..season_split import SplitProgress, run_split
from .workflow import start_workflow

router = APIRouter(prefix="/import", dependencies=[Depends(require_master)])

_FILTERS = ("all", "arbitrate", "duplicate", "ready")


def _current_view(request: Request) -> tuple[ImportView, bool]:
    """
    Construit la vue courante et relance la préparation du lot si besoin.

    Returns:
        (vue, preparing) : ``preparing`` vaut True tant qu'une reconstruction
        du lot tourne (l'écran se rafraîchit alors tout seul).
    """
    state = request.app.state
    container = state.container
    service = container.validation_service()
    pendings = service.list_pending()
    validated = service.list_validated()

    task = ensure_batch_fresh(state, container) if validated else None
    preparing = task is not None and not task.done()

    progress = getattr(state, "workflow_progress", None)
    incomplete = list(getattr(progress, "incomplete_files", None) or [])

    view = build_import_view(
        pendings,
        validated,
        getattr(state, "transfer_batch", None),
        incomplete,
        container.config().storage_dir,
    )
    return view, preparing


def _duplicate_entries(view: ImportView, batch: list[dict] | None) -> dict[str, dict]:
    """
    Par groupe doublon, l'entrée lue par la carte et le dialogue de comparaison
    (clés lues par import/_dup_data_attrs.html).
    """
    stats = new_group_stats(batch or [])
    entries = {}
    for group in view.duplicates:
        t = group.items[0].transfer
        source = t.get("source")
        size = source.stat().st_size if source and source.exists() else 0
        entries[group.label] = {
            "title": t.get("title", ""),
            "year": t.get("year"),
            "new_filename": t.get("new_filename", ""),
            "source_size": _format_size(size) if size else "?",
            "duplicate": duplicate_info_for(t, stats),
            "duplicate_group_key": f"{t.get('title', '')}|{t.get('year')}",
        }
    return entries


def _context(request: Request, active_filter: str = "all") -> dict:
    view, preparing = _current_view(request)
    state = request.app.state
    progress = getattr(state, "workflow_progress", None)
    prepare_error = None
    if not preparing:
        prepare_error = getattr(
            getattr(state, "batch_prepare_progress", None), "error", None
        )
    # Absent du lot alors qu'aucune préparation n'est en cours ni attendue : le
    # fichier a été écarté, inutile de rafraîchir en boucle.
    is_waiting = view.counts["preparing"] > 0 and getattr(
        state, "transfer_batch_stale", False
    )
    return {
        "view": view,
        "dup_entries": _duplicate_entries(
            view, getattr(request.app.state, "transfer_batch", None)
        ),
        "counts": view.counts,
        "preparing": preparing or is_waiting,
        "skip_reasons": getattr(state, "transfer_batch_skipped", None) or {},
        "prepare_error": prepare_error,
        "active_filter": active_filter if active_filter in _FILTERS else "all",
        "last_scan": progress if progress and progress.complete else None,
    }


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse, include_in_schema=False)
async def import_index(request: Request, filter: str = "all"):
    """Page complète : colonne de gauche, vue d'ensemble, barre du bas."""
    return templates.TemplateResponse(
        request, "import/index.html", _context(request, filter)
    )


@router.get("/overview", response_class=HTMLResponse)
async def import_overview(request: Request, filter: str = "all"):
    """Vue d'ensemble, avec la colonne et la barre du bas mises à jour (oob)."""
    return _render_overview(request, active_filter=filter)


@router.get("/sidebar", response_class=HTMLResponse)
async def import_sidebar(request: Request, filter: str = "all"):
    """Colonne de gauche seule (changement de filtre)."""
    return templates.TemplateResponse(
        request, "import/_sidebar.html", _context(request, filter)
    )


def render_columns(request: Request) -> str:
    """Colonne de gauche et barre du bas, à joindre à un fragment (oob)."""
    ctx = {**_context(request), "oob": True, "request": request}
    return "".join(
        templates.get_template(f"import/{name}.html").render(ctx)
        for name in ("_sidebar", "_footer")
    )


def _next_to_arbitrate(view: ImportView) -> str | None:
    """Premier fichier à arbitrer, dans l'ordre de la colonne de gauche."""
    for group in view.to_arbitrate:
        if group.items:
            return group.items[0].pending_id
    return None


def _render_overview(request: Request, message: str = "", active_filter: str = "all"):
    """Vue d'ensemble, avec la colonne et la barre du bas mises à jour (oob)."""
    ctx = _context(request, active_filter)
    ctx["oob"] = True
    ctx["message"] = message
    return templates.TemplateResponse(request, "import/_overview.html", ctx)


async def _render_item_or_overview(
    request: Request, pending_id: str | None, message: str = "", page: int = 1
):
    """
    Zone de droite : l'arbitrage du fichier demandé (à défaut, du premier
    fichier à arbitrer) s'il est encore à arbitrer, sinon la vue d'ensemble.
    La colonne et la barre du bas suivent (oob).
    """
    ctx = _context(request)
    ctx["oob"] = True
    ctx["message"] = message
    pending_id = pending_id or _next_to_arbitrate(ctx["view"])
    container = request.app.state.container
    pending = (
        container.validation_service().get_pending_by_id(pending_id)
        if pending_id
        else None
    )
    arbitrable = {i.pending_id for g in ctx["view"].to_arbitrate for i in g.items}
    if pending is None or pending.id not in arbitrable:
        return templates.TemplateResponse(request, "import/_overview.html", ctx)

    checks = get_checks(request.app.state)
    verdict = checks.verdict_for(pending.id, parse_candidates(pending.candidates))
    best = verdict.recommended if verdict else None
    ctx.update(
        await build_detail_context(
            container, pending, page, first=best.candidate.result if best else None
        )
    )
    ctx["credits"] = verdict
    ctx["credits_running"] = checks.is_running(pending.id)
    ctx["credits_missing"] = await asyncio.to_thread(missing_prerequisites)
    ctx["choose_url"] = f"/import/item/{pending.id}/choose"
    return templates.TemplateResponse(request, "import/_item.html", ctx)


@router.get("/item/{pending_id}", response_class=HTMLResponse)
async def import_item(request: Request, pending_id: str, page: int = Query(1, ge=1)):
    """Arbitrage d'un fichier dans la zone de droite."""
    return await _render_item_or_overview(request, pending_id, page=page)


@router.get("/next", response_class=HTMLResponse)
async def import_next(request: Request):
    """Premier fichier à arbitrer (bouton « Arbitrer »)."""
    return await _render_item_or_overview(request, None)


def _arbitration_blocked(state) -> str:
    """
    Message si un scan ou une fusion travaille sur la file d'arbitrage.

    Un rangement ne bloque pas : il ne touche qu'aux fichiers déjà prêts, et
    l'utilisateur peut arbitrer les autres en attendant.
    """
    return busy_message(state, ignore=("transfer_progress",))


@router.post("/item/{pending_id}/choose", response_class=HTMLResponse)
async def import_choose(
    request: Request,
    pending_id: str,
    candidate_id: str = Form(...),
    source: str = Form(...),
    title: str = Form(""),
    year: str = Form(""),
):
    """Retient un candidat (cascade série), puis passe au fichier suivant."""
    busy = _arbitration_blocked(request.app.state)
    if busy:
        return _render_overview(request, busy)
    service = request.app.state.container.validation_service()
    pending = service.get_pending_by_id(pending_id)
    message = ""
    if pending is not None:
        try:
            selected, auto_count = await apply_choice(
                service, pending, candidate_id, source, title, year
            )
            mark_batch_stale(request.app.state)
            message = f"Retenu : {selected.title or candidate_id}"
            if auto_count:
                message += f" (+ {auto_count} épisode(s) de la même série)"
        except ValueError as exc:
            logger.warning("Choix refusé pour {} : {}", pending_id, exc)
            return await _render_item_or_overview(
                request, pending_id, message=f"Erreur : {exc}"
            )

    return await _render_item_or_overview(request, None, message=message)


@router.post("/item/{pending_id}/ignore", response_class=HTMLResponse)
async def import_ignore(request: Request, pending_id: str):
    """Ignore un fichier (rejet), puis passe au fichier suivant."""
    busy = _arbitration_blocked(request.app.state)
    if busy:
        return _render_overview(request, busy)
    service = request.app.state.container.validation_service()
    pending = service.get_pending_by_id(pending_id)
    message = ""
    if pending is not None:
        service.reject_pending(pending)
        message = "Fichier ignoré : il reste dans les téléchargements."
    return await _render_item_or_overview(request, None, message=message)


@router.post("/item/{pending_id}/credits", response_class=HTMLResponse)
async def import_credits(request: Request, pending_id: str):
    """Lance la lecture du générique d'un fichier à arbitrer (tâche de fond)."""
    state = request.app.state
    service = state.container.validation_service()
    pending = service.get_pending_by_id(pending_id)
    checks = get_checks(state)
    message = busy_message(state)
    if checks.running is not None:
        message = "Un générique est déjà en cours de lecture : attends sa fin."
    missing = await asyncio.to_thread(missing_prerequisites)
    if missing:
        message = f"Erreur : {missing}"
    candidates = parse_candidates(pending.candidates) if pending else []
    video = pending.video_file if pending else None
    # Aucun await entre ce contrôle et l'affectation : deux clics rapprochés ne
    # lancent pas deux lectures
    if not message and candidates and video and video.path and not checks.running:
        checks.done.pop(pending_id, None)
        checks.running = CreditsCheck(pending_id, candidate_keys(candidates))
        is_series = _is_series(candidates, video.filename or video.path.name)
        state.credits_task = asyncio.create_task(
            run_check(checks, service, pending, is_series)
        )
    return await _render_item_or_overview(request, pending_id, message=message)


@router.get("/item/{pending_id}/credits", response_class=HTMLResponse)
async def import_credits_progress(request: Request, pending_id: str):
    """Fin de lecture : réaffiche le fichier avec le résultat."""
    if get_checks(request.app.state).is_running(pending_id):
        # 204 : htmx laisse l'affichage tel quel
        return Response(status_code=204)
    return await _render_item_or_overview(request, pending_id)


@router.post("/item/{pending_id}/change", response_class=HTMLResponse)
async def import_change(request: Request, pending_id: str):
    """
    Renvoie un fichier prêt en arbitrage (toute la série pour un épisode),
    le retire du lot et ouvre son arbitrage.
    """
    busy = busy_message(request.app.state)
    if busy:
        return _render_overview(request, busy)
    service = request.app.state.container.validation_service()
    pending = service.get_pending_by_id(pending_id)
    message = ""
    if pending is not None:
        sent_back = send_back_pending(request.app.state, service, pending)
        message = "Renvoyé en arbitrage"
        if len(sent_back) > 1:
            message += f" avec {len(sent_back) - 1} autre(s) épisode(s)"
    return await _render_item_or_overview(request, pending_id, message=message)


@router.post("/duplicate", response_class=HTMLResponse)
async def import_duplicate(
    request: Request,
    title: str = Form(...),
    year: str = Form(""),
    choice: DuplicateChoice = Form(...),
):
    """Tranche un doublon (cascade série : même titre + année) ; il devient prêt."""
    busy = busy_message(request.app.state)
    if busy:
        return _render_overview(request, busy)
    transfers = getattr(request.app.state, "transfer_batch", None) or []
    count = resolve_duplicate_in_batch(transfers, title, year, choice)
    return _render_overview(request, f"Doublon tranché : {title}" if count else "")


def _unchecked_seasons_message(state, transfers: list[dict]) -> str:
    """
    Message si des épisodes prêts risquent un numéro décalé, sinon chaîne vide.

    Le découpage des saisons est vérifié par le scan et gardé en mémoire : il
    est perdu au redémarrage du service.
    """
    episode_ids = {t["pending"].id for t in transfers if t.get("is_series")}
    if not episode_ids:
        return ""
    scan = getattr(state, "workflow_progress", None)
    if scan is None or scan.error:
        return (
            "Erreur : aucun scan réussi depuis le démarrage du service ou la "
            "dernière fusion. Clique sur "
            "« Rescanner » pour vérifier la numérotation des épisodes avant de ranger."
        )
    seasons = [
        f"{g.series_title} saison {g.season_number}"
        for g in scan.anomaly_groups
        if g.season_pending_ids & episode_ids
    ]
    if seasons:
        return (
            f"Erreur : {', '.join(seasons)} a plus de fichiers que d'épisodes. "
            "Traite d'abord les « Cas particuliers »."
        )
    return ""


async def _store_then_refresh(state, container, transfers, progress) -> None:
    """Range les prêts, puis marque le lot périmé pour ce qui reste."""
    try:
        await _run_web_transfer(container, transfers, progress)
    finally:
        mark_batch_stale(state)


@router.post("/store", response_class=HTMLResponse)
async def import_store(request: Request):
    """
    Range seulement les fichiers prêts ; les fichiers à arbitrer et les
    doublons non tranchés restent en attente avec leurs choix.
    """
    state = request.app.state
    busy = busy_message(state)
    if busy:
        return _render_overview(request, busy)

    if get_checks(state).running is not None:
        return _render_overview(
            request, "Un générique est en cours de lecture : attends sa fin."
        )

    view, preparing = _current_view(request)
    if preparing:
        # Le lot en mémoire ne reflète plus les derniers choix
        return _render_overview(
            request, "Les fichiers sont en préparation : réessaie dans un instant."
        )
    if not view.ready_transfers:
        return _render_overview(request, "Aucun fichier prêt à ranger.")
    unchecked = _unchecked_seasons_message(state, view.ready_transfers)
    if unchecked:
        return _render_overview(request, unchecked)

    progress = TransferProgress()
    state.transfer_progress = progress
    state.transfer_task = asyncio.create_task(
        _store_then_refresh(
            state, state.container, list(view.ready_transfers), progress
        )
    )
    return templates.TemplateResponse(
        request,
        "import/_store_progress.html",
        {"progress": progress, "report_url": "/import/report"},
    )


@router.get("/report", response_class=HTMLResponse)
async def import_report(request: Request):
    """Compte rendu du dernier rangement (après la fin du SSE)."""
    ctx = _context(request)
    ctx["oob"] = True
    progress = getattr(request.app.state, "transfer_progress", None)
    no_record = [
        e for e in (progress.error_files if progress else []) if "fiche non créée" in e
    ]
    ctx.update(
        {
            "progress": progress,
            "no_record_files": no_record,
            "error_files": [
                e
                for e in (progress.error_files if progress else [])
                if e not in no_record
            ],
        }
    )
    return templates.TemplateResponse(request, "import/_report.html", ctx)


@router.post("/scan", response_class=HTMLResponse)
async def import_scan(request: Request):
    """Relance le scan des téléchargements (workflow complet) ; progression à droite."""
    state = request.app.state
    busy = busy_message(state)
    if busy:
        return _render_overview(request, busy)
    progress = start_workflow(state, state.container)
    return templates.TemplateResponse(
        request,
        "import/_scan_progress.html",
        {"progress": progress, "report_url": "/import/overview"},
    )


@router.post("/split", response_class=HTMLResponse)
async def import_split(
    request: Request, tvdb_id: int = Form(...), season: int = Form(...)
):
    """Fusionne les parties d'une saison mal découpée, puis la renumérote."""
    state = request.app.state
    busy = busy_message(state)
    if busy:
        return _render_overview(request, busy)
    last_scan = getattr(state, "workflow_progress", None)
    group = next(
        (
            g
            for g in (last_scan.anomaly_groups if last_scan else [])
            if g.tvdb_id == tvdb_id and g.season_number == season
        ),
        None,
    )
    if group is None or not group.can_merge:
        return _render_overview(request, "Fusion introuvable : relance un scan.")

    progress = SplitProgress(
        label=f"{group.series_title} · Saison {season}", total=len(group.split.merges)
    )
    state.split_progress = progress
    state.split_task = asyncio.create_task(
        run_split(state, state.container, group, progress)
    )
    return templates.TemplateResponse(
        request, "import/_split_progress.html", {"progress": progress}
    )


@router.get("/split/progress", response_class=HTMLResponse)
async def import_split_progress(request: Request):
    """Avancement de la fusion ; vue d'ensemble et résultat une fois terminée."""
    progress = getattr(request.app.state, "split_progress", None)
    if progress is None or progress.complete:
        return _render_overview(request, progress.message if progress else "")
    # 204 : htmx laisse l'affichage tel quel (le recharger le ferait clignoter)
    return Response(status_code=204)
