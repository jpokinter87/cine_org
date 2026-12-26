"""
Routes de validation des fichiers vidéo.

L'arbitrage se fait dans l'écran Import (routes/import_.py), qui réutilise
d'ici le contexte du détail (build_detail_context), le choix avec sa cascade
série (apply_choice), « Visionner » et les recherches manuelles (par titre et
par ID externe). Les anciennes pages redirigent vers /import.
"""

import html
import logging
import re
from typing import Literal, Optional
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ...adapters.api.retry import RateLimitError
from ...adapters.cli.helpers import _looks_like_episode
from ...core.ports.api_clients import MediaDetails, SearchResult
from ...utils.helpers import filename_title, parse_candidates
from ..deps import templates

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/validation")

ExternalIdType = Literal["tmdb", "tvdb", "imdb"]


async def lookup_external_id(
    service, id_type: ExternalIdType, id_value: str, is_series: bool = False
) -> tuple[Optional[MediaDetails], str]:
    """
    Recherche par ID externe, pour l'arbitrage et la ré-association.

    Returns:
        (fiche, "") ou (None, message HTML expliquant l'absence de résultat).
    """
    id_value = id_value.strip()
    # Normaliser l'ID IMDB : ajouter le préfixe 'tt' si absent
    if id_type == "imdb" and id_value.isdigit():
        id_value = f"tt{id_value}"
    try:
        details = await service.search_by_external_id(
            id_type, id_value, is_series=is_series
        )
    except (httpx.HTTPError, RateLimitError) as exc:
        logger.warning("Recherche par ID %s %s échouée : %s", id_type, id_value, exc)
        return None, f"{id_type.upper()} ne répond pas, réessaie dans un instant."
    if details is None:
        return None, no_result_text(id_type, id_value)
    return details, ""


def no_result_text(id_type: str, id_value: str) -> str:
    """Message « aucun résultat » d'une recherche par ID, saisie échappée."""
    return (
        f"Aucun résultat pour {html.escape(id_type.upper())} ID : "
        f"<strong>{html.escape(id_value)}</strong>"
    )


# Nombre max de candidats enrichis par page détail
_MAX_ENRICHED_CANDIDATES = 10

# Sources dont un candidat validé désigne une série (déclenchent la cascade)
_SERIES_SOURCES = ("tvdb", "tmdb_tv")


# S01E01, S1E1, S01E100 ou 1x01 (mais pas 1920x1080 ni x264)
_EPISODE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:S\d{1,2}[ ._-]?E\d{1,3}|\d{1,2}x\d{2,3}(?!\d))", re.IGNORECASE
)


def _is_series(candidates: list[SearchResult], filename: str) -> bool:
    """Détecte si le fichier est une série (source tvdb, SxxExx ou 1x01)."""
    if candidates and candidates[0].source == "tvdb":
        return True
    return bool(_EPISODE_RE.search(filename))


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


@router.get("/")
async def validation_list():
    """Ancienne page Validation : remplacée par l'écran Import."""
    return RedirectResponse(url="/import", status_code=303)


async def build_detail_context(
    container, pending, page: int = 1, first: Optional[SearchResult] = None
) -> dict:
    """
    Contexte d'affichage d'un fichier à arbitrer : infos et candidats enrichis.

    ``first`` désigne un candidat à placer en tête (recommandé par le générique).
    """
    candidates = parse_candidates(pending.candidates)
    if first is not None:
        candidates.sort(key=lambda c: (c.source, c.id) != (first.source, first.id))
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


@router.get("/{pending_id}")
async def validation_detail(pending_id: str):
    """Ancien détail de validation : l'arbitrage se fait dans l'écran Import."""
    return RedirectResponse(url="/import", status_code=303)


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
    ref_title = filename_title(ref_filename).lower().strip() if ref_filename else ""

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
        other_title = filename_title(other_filename).lower().strip()
        if other_title and other_title == ref_title:
            await service.validate_candidate(other, candidate)
            auto_count += 1
            logger.info("Auto-validé (cascade titre): %s", other_filename)

    return auto_count


@router.post("/{pending_id}/play")
async def play_pending(
    request: Request,
    pending_id: str,
    profile: str | None = None,
):
    """Lance le lecteur pour visionner le fichier en attente de validation."""
    from ..deps import master_only
    from ..routes.library.player import _launch_player, _resolve_video_path

    if (denied := master_only(request)) is not None:
        return denied

    container = request.app.state.container
    service = container.validation_service()
    pending = service.get_pending_by_id(pending_id)

    # Repris de l'URL dans le HTML : jamais tel quel
    pending_id = quote(pending_id, safe="")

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
    label = (
        f"Lecture en cours… ({html.escape(pname)})" if pname else "Lecture en cours…"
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

    # Repris de l'URL dans le HTML : jamais tel quel
    pending_id = quote(pending_id, safe="")

    if pid in _active_players:
        proc, is_remote, pname = _active_players[pid]
        if proc.poll() is None:
            # Encore en cours
            label = (
                f"Lecture en cours… ({html.escape(pname)})"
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
        "import/_search_results.html",
        {
            "enriched_candidates": enriched,
            "pending_id": pending_id,
            "query": q,
            "choose_url": f"/import/item/{pending_id}/choose",
        },
    )


@router.get("/{pending_id}/search-id", response_class=HTMLResponse)
async def search_by_id(
    request: Request,
    pending_id: str,
    id_type: ExternalIdType = Query(...),
    id_value: str = Query(...),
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

    # Un episode n'accepte qu'une serie : retenir un film le rangerait en film.
    # L'ID TVDB reste natif, toute la suite (episodes, completude) en depend.
    filename = pending.video_file.filename if pending.video_file else ""
    details, problem = await lookup_external_id(
        service,
        id_type,
        id_value,
        is_series=id_type != "tvdb" and _looks_like_episode(filename),
    )

    if details is None:
        return HTMLResponse(f'<div class="search-empty"><p>{problem}</p></div>')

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
        "import/_search_results.html",
        {
            "enriched_candidates": enriched,
            "pending_id": pending_id,
            "query": f"{id_type}:{id_value}",
            "choose_url": f"/import/item/{pending_id}/choose",
        },
    )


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
