"""
Routes de validation des fichiers vidéo.

Affiche la liste des fichiers en attente et le détail des candidats enrichis
(jaquettes, synopsis, score, acteurs). Gère les actions HTMX : valider,
rejeter, recherche manuelle par titre et recherche par ID externe.
"""

import logging
import re
from typing import Optional

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse

from ...core.ports.api_clients import MediaDetails, SearchResult
from ...utils.helpers import parse_candidates
from ..deps import templates

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/validation")

# Nombre max de candidats enrichis par page détail
_MAX_ENRICHED_CANDIDATES = 10

# Sources dont un candidat validé désigne une série (déclenchent la cascade)
_SERIES_SOURCES = ("tvdb", "tmdb_tv")


def _is_series(candidates: list[SearchResult], filename: str) -> bool:
    """Détecte si le fichier est une série (source tvdb ou pattern SxxExx)."""
    if candidates and candidates[0].source == "tvdb":
        return True
    return bool(re.search(r"[Ss]\d{2}[Ee]\d{2}", filename))


def _format_size(size_bytes: int) -> str:
    """Formate une taille en octets en chaîne lisible."""
    if size_bytes >= 1_073_741_824:
        return f"{size_bytes / 1_073_741_824:.1f} Go"
    if size_bytes >= 1_048_576:
        return f"{size_bytes / 1_048_576:.0f} Mo"
    return f"{size_bytes / 1024:.0f} Ko"


def _format_duration(seconds: Optional[int]) -> Optional[str]:
    """Formate une durée en secondes en chaîne lisible."""
    if not seconds:
        return None
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    if hours:
        return f"{hours}h{minutes:02d}"
    return f"{minutes} min"


def _duration_match_class(
    file_duration: Optional[int], api_duration: Optional[int]
) -> str:
    """Retourne la classe CSS pour la comparaison de durée."""
    if not file_duration or not api_duration:
        return ""
    ratio = abs(file_duration - api_duration) / api_duration
    if ratio <= 0.10:
        return "duration-match"
    if ratio <= 0.25:
        return "duration-close"
    return "duration-mismatch"


def _score_class(score: float) -> str:
    """Retourne la classe CSS pour un score."""
    if score >= 85:
        return "score-high"
    if score >= 60:
        return "score-medium"
    return "score-low"


@router.get("/", response_class=HTMLResponse)
async def validation_list(request: Request):
    """Liste des fichiers en attente de validation."""
    container = request.app.state.container
    service = container.validation_service()
    pending_list = service.list_pending()

    # Préparer les données pour le template
    items = []
    for pending in pending_list:
        candidates = parse_candidates(pending.candidates)
        filename = pending.video_file.filename if pending.video_file else "Inconnu"
        best_score = candidates[0].score if candidates else 0.0
        is_series = _is_series(candidates, filename)

        items.append(
            {
                "id": pending.id,
                "filename": filename,
                "is_series": is_series,
                "candidate_count": len(candidates),
                "best_score": best_score,
                "score_class": _score_class(best_score),
                "created_at": pending.created_at,
            }
        )

    # Trier par date décroissante
    items.sort(key=lambda x: x["created_at"] or "", reverse=True)

    # Préparer les fichiers auto-validés pour la section dédiée
    auto_validated_items = []
    auto_validated_list = service.list_auto_validated()
    for pending in auto_validated_list:
        candidates = parse_candidates(pending.candidates)
        filename = pending.video_file.filename if pending.video_file else "Inconnu"
        is_series = _is_series(candidates, filename)

        # Trouver le candidat sélectionné
        selected_title = None
        selected_score = 0.0
        if pending.selected_candidate_id:
            for c in candidates:
                cid = c.id if hasattr(c, "id") else c.get("id", "")
                if cid == pending.selected_candidate_id:
                    selected_title = c.title if hasattr(c, "title") else c.get("title")
                    selected_score = (
                        c.score if hasattr(c, "score") else c.get("score", 0.0)
                    )
                    break

        auto_validated_items.append(
            {
                "id": pending.id,
                "filename": filename,
                "is_series": is_series,
                "selected_title": selected_title or pending.selected_candidate_id,
                "selected_score": selected_score,
                "score_class": _score_class(selected_score),
            }
        )

    # Vérifier s'il y a des fichiers validés prêts au transfert
    # (affiché quand il ne reste plus de pending manuels)
    validated_list = service.list_validated() if not items else []
    has_validated = len(validated_list) > 0

    # Détection du paramètre all_done (dernière validation terminée)
    all_done = request.query_params.get("all_done") == "1"

    return templates.TemplateResponse(
        request,
        "validation/list.html",
        {
            "items": items,
            "total": len(items),
            "has_validated": has_validated,
            "auto_validated_items": auto_validated_items,
            "all_done": all_done,
        },
    )


async def build_detail_context(container, pending, page: int = 1) -> dict:
    """Contexte d'affichage d'un fichier à arbitrer : infos et candidats enrichis."""
    candidates = parse_candidates(pending.candidates)
    filename = pending.video_file.filename if pending.video_file else "Inconnu"
    is_series = _is_series(candidates, filename)

    # Infos du fichier
    file_info = {
        "filename": filename,
        "size": _format_size(pending.video_file.size_bytes)
        if pending.video_file
        else None,
        "duration": None,
        "duration_seconds": None,
    }
    if pending.video_file and pending.video_file.media_info:
        dur = pending.video_file.media_info.duration_seconds
        file_info["duration"] = _format_duration(dur)
        file_info["duration_seconds"] = dur

    # Pagination
    total_candidates = len(candidates)
    total_pages = max(
        1, (total_candidates + _MAX_ENRICHED_CANDIDATES - 1) // _MAX_ENRICHED_CANDIDATES
    )
    page = min(page, total_pages)
    start = (page - 1) * _MAX_ENRICHED_CANDIDATES
    end = start + _MAX_ENRICHED_CANDIDATES
    page_candidates = candidates[start:end]

    # Enrichir les candidats de la page courante
    enriched = []
    for candidate in page_candidates:
        details = await _fetch_details(container, candidate.source, candidate.id)
        enriched.append(
            {
                "candidate": candidate,
                "details": details,
                "score_class": _score_class(candidate.score),
                "duration_str": _format_duration(details.duration_seconds)
                if details
                else None,
                "duration_class": _duration_match_class(
                    file_info["duration_seconds"],
                    details.duration_seconds if details else None,
                ),
            }
        )

    return {
        "pending": pending,
        "file_info": file_info,
        "is_series": is_series,
        "enriched_candidates": enriched,
        "total_candidates": total_candidates,
        "page": page,
        "total_pages": total_pages,
        "start_index": start,
    }


@router.get("/{pending_id}", response_class=HTMLResponse)
async def validation_detail(
    request: Request,
    pending_id: str,
    page: int = Query(1, ge=1),
):
    """Détail d'un fichier avec candidats enrichis (paginé)."""
    container = request.app.state.container
    service = container.validation_service()
    pending = service.get_pending_by_id(pending_id)

    if pending is None:
        return templates.TemplateResponse(
            request,
            "validation/not_found.html",
            {"pending_id": pending_id},
            status_code=404,
        )

    return templates.TemplateResponse(
        request,
        "validation/detail.html",
        await build_detail_context(container, pending, page),
    )


async def apply_choice(
    service, pending, candidate_id: str, source: str, title: str = "", year: str = ""
) -> tuple[SearchResult, int]:
    """
    Valide le candidat choisi pour un fichier, puis la cascade série.

    Returns:
        (candidat retenu, nombre d'autres épisodes auto-validés).

    Raises:
        ValueError: si le service refuse la validation.
    """
    # Trouver le SearchResult correspondant parmi les candidats
    candidates = parse_candidates(pending.candidates)
    selected = None
    for c in candidates:
        if c.id == candidate_id and c.source == source:
            selected = c
            break

    # Si non trouvé dans les candidats existants (résultat de recherche manuelle),
    # créer un SearchResult avec le titre transmis par le formulaire
    if selected is None:
        year_int = int(year) if year and year.strip() else None
        selected = SearchResult(
            id=candidate_id,
            title=title,
            year=year_int,
            source=source,
            score=0.0,
        )

    await service.validate_candidate(pending, selected)

    # Auto-valider les autres épisodes de la même série (sources série :
    # tvdb, ou tmdb_tv quand la validation vient d'une recherche par ID externe)
    auto_count = 0
    if selected.source in _SERIES_SOURCES:
        auto_count = await _auto_validate_series_episodes(service, pending, selected)

    return selected, auto_count


@router.post("/{pending_id}/validate", response_class=HTMLResponse)
async def validate_candidate(
    request: Request,
    pending_id: str,
    candidate_id: str = Form(...),
    source: str = Form(...),
    title: str = Form(""),
    year: str = Form(""),
):
    """Valide un candidat sélectionné via HTMX."""
    container = request.app.state.container
    service = container.validation_service()
    pending = service.get_pending_by_id(pending_id)

    if pending is None:
        return HTMLResponse(
            '<div class="action-msg action-error">Fichier introuvable.</div>',
            status_code=404,
        )

    try:
        selected, auto_count = await apply_choice(
            service, pending, candidate_id, source, title, year
        )
    except ValueError as exc:
        logger.warning("Erreur validation %s: %s", pending_id, exc)
        return HTMLResponse(
            f'<div class="action-msg action-error">Erreur : {exc}</div>',
        )

    title = selected.title or candidate_id
    if auto_count > 0:
        msg = (
            f"Validé : <strong>{title}</strong> "
            f"+ {auto_count} autre(s) épisode(s) auto-validé(s) — Redirection…"
        )
    else:
        msg = f"Validé : <strong>{title}</strong> — Redirection…"

    html = (
        f'<div class="action-msg action-success">'
        f'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        f'width="18" height="18"><polyline points="20 6 9 17 4 12"/></svg>'
        f"{msg}"
        f"</div>"
    )
    response = HTMLResponse(html)

    # Vérifier s'il reste des fichiers en attente de validation manuelle
    remaining = service.list_pending()
    remaining_manual = [p for p in remaining if not p.auto_validated]
    redirect_url = "/validation?all_done=1" if not remaining_manual else "/validation"
    response.headers["HX-Redirect"] = redirect_url
    return response


def _get_filename(pending) -> str:
    """Retourne le nom de fichier depuis filename ou path.name."""
    vf = pending.video_file
    if not vf:
        return ""
    return vf.filename or (vf.path.name if vf.path else "")


async def _auto_validate_series_episodes(service, pending, candidate) -> int:
    """Auto-valide les autres épisodes de la même série.

    Parcourt les pending restants et valide ceux qui ont le même
    candidat TVDB (même ID) dans leur liste de candidats.

    Fallback : si un épisode n'a aucun candidat (recherche initiale sans
    résultat), compare le titre guessit — même série ⇒ auto-validation
    avec le candidat choisi manuellement.

    Returns:
        Nombre d'épisodes auto-validés.
    """
    from guessit import guessit

    from ...core.entities.video import ValidationStatus

    candidate_id = candidate.id
    auto_count = 0

    remaining = [
        p
        for p in service.list_pending()
        if p.validation_status == ValidationStatus.PENDING
        and not p.auto_validated
        and p.id != pending.id
    ]

    # Titre guessit de l'épisode validé (pour le fallback par nom de fichier)
    ref_filename = _get_filename(pending)
    ref_title = (
        guessit(ref_filename).get("title", "").lower().strip() if ref_filename else ""
    )

    for other in remaining:
        other_candidates = parse_candidates(other.candidates)
        matching = [
            c
            for c in other_candidates
            if c.id == candidate_id and c.source == candidate.source
        ]
        if matching:
            # Cas normal : même candidat dans la liste
            await service.validate_candidate(other, matching[0])
            auto_count += 1
            fname = _get_filename(other) or "?"
            logger.info("Auto-validé (cascade série): %s", fname)
            continue

        # Fallback : le candidat validé manuellement (recherche par titre ou par
        # ID externe) n'est présent dans aucun candidat de l'épisode. On se rabat
        # sur le titre guessit — même titre + fichier détecté série ⇒ même série.
        if not ref_title:
            continue
        other_filename = _get_filename(other)
        if not other_filename or not _is_series(other_candidates, other_filename):
            continue
        other_title = guessit(other_filename).get("title", "").lower().strip()
        if other_title and other_title == ref_title:
            await service.validate_candidate(other, candidate)
            auto_count += 1
            logger.info("Auto-validé (cascade titre): %s", other_filename)

    return auto_count


@router.post("/{pending_id}/reset", response_class=HTMLResponse)
async def reset_to_pending(request: Request, pending_id: str):
    """Remet un fichier auto-validé en statut pending pour re-validation."""
    container = request.app.state.container
    service = container.validation_service()
    pending = service.get_pending_by_id(pending_id)

    if pending is None:
        return HTMLResponse(
            '<div class="action-msg action-error">Fichier introuvable.</div>',
            status_code=404,
        )

    candidate_id = pending.selected_candidate_id
    service.reset_to_pending(pending)

    # Cascade série : renvoyer tous les épisodes du même candidat
    cascade_count = 0
    if candidate_id:
        for other in service.list_auto_validated():
            if other.id != pending_id and other.selected_candidate_id == candidate_id:
                service.reset_to_pending(other)
                cascade_count += 1

    if cascade_count > 0:
        msg = (
            f"Fichier + {cascade_count} autre(s) épisode(s) remis en attente. "
            "Redirection\u2026"
        )
    else:
        msg = "Fichier remis en attente de validation. Redirection\u2026"

    html = (
        '<div class="action-msg action-success">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        'width="18" height="18"><polyline points="1 4 1 10 7 10"/>'
        f'<path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/></svg>'
        f"{msg}"
        "</div>"
    )
    response = HTMLResponse(html)
    response.headers["HX-Redirect"] = "/validation"
    return response


@router.post("/{pending_id}/reject", response_class=HTMLResponse)
async def reject_pending(
    request: Request,
    pending_id: str,
):
    """Rejette un fichier en attente via HTMX."""
    container = request.app.state.container
    service = container.validation_service()
    pending = service.get_pending_by_id(pending_id)

    if pending is None:
        return HTMLResponse(
            '<div class="action-msg action-error">Fichier introuvable.</div>',
            status_code=404,
        )

    service.reject_pending(pending)
    html = (
        '<div class="action-msg action-warning">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        'width="18" height="18"><line x1="18" y1="6" x2="6" y2="18"/>'
        '<line x1="6" y1="6" x2="18" y2="18"/></svg>'
        "Fichier rejeté. Redirection…"
        "</div>"
    )
    response = HTMLResponse(html)
    response.headers["HX-Redirect"] = "/validation"
    return response


@router.post("/{pending_id}/play")
async def play_pending(
    request: Request,
    pending_id: str,
    profile: str | None = None,
):
    """Lance le lecteur pour visionner le fichier en attente de validation."""
    from ..routes.library.player import _launch_player, _resolve_video_path

    container = request.app.state.container
    service = container.validation_service()
    pending = service.get_pending_by_id(pending_id)

    if pending is None or not pending.video_file or not pending.video_file.path:
        return HTMLResponse(
            '<span class="play-error"'
            f' hx-get="/validation/{pending_id}/play-status/0"'
            ' hx-trigger="load delay:4s"'
            ' hx-swap="outerHTML">'
            "Fichier introuvable</span>",
        )

    resolved = _resolve_video_path(str(pending.video_file.path))
    if not resolved:
        return HTMLResponse(
            '<span class="play-error"'
            f' hx-get="/validation/{pending_id}/play-status/0"'
            ' hx-trigger="load delay:4s"'
            ' hx-swap="outerHTML">'
            "Fichier introuvable sur le disque</span>",
        )

    pid, is_remote, pname = _launch_player(resolved, profile_name=profile)

    # Retourner un fragment "Lecture en cours" avec polling pour revenir au bouton
    import html as _html

    label = (
        f"Lecture en cours… ({_html.escape(pname)})" if pname else "Lecture en cours…"
    )
    html_resp = (
        f'<span class="play-launched"'
        f' hx-get="/validation/{pending_id}/play-status/{pid}"'
        f' hx-trigger="load delay:2s"'
        f' hx-swap="outerHTML">'
        f"{label}</span>"
    )
    return HTMLResponse(html_resp)


@router.get("/{pending_id}/play-status/{pid}")
async def play_status_pending(
    request: Request,
    pending_id: str,
    pid: int,
):
    """Verifie si le lecteur tourne encore, sinon retourne le bouton Visionner."""
    from ..routes.library.player import _active_players

    if pid in _active_players:
        proc, is_remote, pname = _active_players[pid]
        if proc.poll() is None:
            # Encore en cours
            import html as _html

            label = (
                f"Lecture en cours… ({_html.escape(pname)})"
                if pname
                else "Lecture en cours…"
            )
            return HTMLResponse(
                f'<span class="play-launched"'
                f' hx-get="/validation/{pending_id}/play-status/{pid}"'
                f' hx-trigger="load delay:2s"'
                f' hx-swap="outerHTML">'
                f"{label}</span>"
            )
        del _active_players[pid]

    # Lecture terminee : retourner le bouton Visionner
    return HTMLResponse(
        f'<button class="action-btn-play"'
        f' hx-post="/validation/{pending_id}/play"'
        f' hx-swap="outerHTML">'
        f'<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="14" height="14">'
        f'<polygon points="5 3 19 12 5 21 5 3"/></svg>'
        f" Visionner</button>"
    )


@router.get("/{pending_id}/search", response_class=HTMLResponse)
async def search_manual(
    request: Request,
    pending_id: str,
    q: str = Query("", min_length=1),
    year: Optional[str] = Query(None),
    target: str = Query("validation"),
):
    """Recherche manuelle par titre via HTMX."""
    container = request.app.state.container
    service = container.validation_service()
    pending = service.get_pending_by_id(pending_id)

    if pending is None:
        return HTMLResponse(
            '<div class="action-msg action-error">Fichier introuvable.</div>',
            status_code=404,
        )

    candidates = parse_candidates(pending.candidates)
    filename = pending.video_file.filename if pending.video_file else ""
    is_series = _is_series(candidates, filename)

    # Convertir year string → int (le formulaire HTML envoie "" si vide)
    year_int: Optional[int] = None
    if year and year.strip():
        try:
            year_int = int(year.strip())
        except ValueError:
            year_int = None

    # Recherche via le service
    results = await service.search_manual(q, is_series=is_series, year=year_int)

    # Scorer les résultats
    matcher = container.matcher_service()
    file_duration = None
    if pending.video_file and pending.video_file.media_info:
        file_duration = pending.video_file.media_info.duration_seconds

    scored = matcher.score_results(
        results,
        q,
        query_year=year_int,
        query_duration=file_duration,
        is_series=is_series,
    )

    # Enrichir les top-10
    enriched = []
    for candidate in scored[:_MAX_ENRICHED_CANDIDATES]:
        details = await _fetch_details(container, candidate.source, candidate.id)
        enriched.append(
            {
                "candidate": candidate,
                "details": details,
                "score_class": _score_class(candidate.score),
                "duration_str": _format_duration(details.duration_seconds)
                if details
                else None,
                "duration_class": _duration_match_class(
                    file_duration, details.duration_seconds if details else None
                ),
            }
        )

    return templates.TemplateResponse(
        request,
        "validation/_search_results.html",
        {
            "enriched_candidates": enriched,
            "pending_id": pending_id,
            "query": q,
            **_choose_target(target, pending_id),
        },
    )


@router.get("/{pending_id}/search-id", response_class=HTMLResponse)
async def search_by_id(
    request: Request,
    pending_id: str,
    id_type: str = Query(...),
    id_value: str = Query(...),
    target: str = Query("validation"),
):
    """Recherche par ID externe (TMDB/TVDB/IMDB) via HTMX."""
    container = request.app.state.container
    service = container.validation_service()
    pending = service.get_pending_by_id(pending_id)

    if pending is None:
        return HTMLResponse(
            '<div class="action-msg action-error">Fichier introuvable.</div>',
            status_code=404,
        )

    # Normaliser l'ID IMDB : ajouter le préfixe 'tt' si absent
    if id_type == "imdb" and id_value.isdigit():
        id_value = f"tt{id_value}"

    details = await service.search_by_external_id(id_type, id_value)

    if details is None:
        return HTMLResponse(
            '<div class="search-empty">'
            f"<p>Aucun résultat pour {id_type.upper()} ID : <strong>{id_value}</strong></p>"
            "</div>"
        )

    # Construire un enriched candidate à partir des details
    file_duration = None
    if pending.video_file and pending.video_file.media_info:
        file_duration = pending.video_file.media_info.duration_seconds

    enriched = [
        {
            "candidate": SearchResult(
                id=details.id,
                title=details.title or id_value,
                year=details.year,
                score=100.0,
                source="tmdb_tv"
                if details.is_tv
                else (id_type if id_type != "imdb" else "tmdb"),
            ),
            "details": details,
            "score_class": "score-high",
            "duration_str": _format_duration(details.duration_seconds)
            if details
            else None,
            "duration_class": _duration_match_class(
                file_duration, details.duration_seconds if details else None
            ),
        }
    ]

    return templates.TemplateResponse(
        request,
        "validation/_search_results.html",
        {
            "enriched_candidates": enriched,
            "pending_id": pending_id,
            "query": f"{id_type}:{id_value}",
            **_choose_target(target, pending_id),
        },
    )


def _choose_target(target: str, pending_id: str) -> dict:
    """Depuis l'écran Import, les cartes candidats postent vers /import."""
    if target == "import":
        return {"choose_url": f"/import/item/{pending_id}/choose"}
    return {}


async def _fetch_details(
    container, source: str, media_id: str
) -> Optional[MediaDetails]:
    """Récupère les détails d'un média via le client API approprié."""
    try:
        if source in ("tmdb", "tmdb_tv"):
            client = container.tmdb_client()
            api_key = getattr(client, "_api_key", None)
            if not api_key:
                return None
            if source == "tmdb_tv":
                return await client.get_tv_details(media_id)
            return await client.get_details(media_id)
        elif source == "tvdb":
            client = container.tvdb_client()
            api_key = getattr(client, "_api_key", None)
            if not api_key:
                return None
            return await client.get_details(media_id)
    except Exception:
        return None
    return None
