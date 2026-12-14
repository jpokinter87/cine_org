"""
Écran Import : un seul écran pour scanner, arbitrer et ranger.

Remplace les pages Traitement, Validation et Transfert. La colonne de gauche
liste les fichiers par statut ; la zone de droite affiche la vue d'ensemble
ou l'arbitrage d'un fichier ; la barre du bas range les fichiers prêts.
"""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from ..deps import templates
from ..import_state import ImportView, build_import_view
from .transfer import ensure_batch_fresh

router = APIRouter(prefix="/import")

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


def _context(request: Request, active_filter: str = "all") -> dict:
    view, preparing = _current_view(request)
    progress = getattr(request.app.state, "workflow_progress", None)
    return {
        "view": view,
        "counts": view.counts,
        "preparing": preparing or view.counts["preparing"] > 0,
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
    ctx = _context(request, filter)
    ctx["oob"] = True
    return templates.TemplateResponse(request, "import/_overview.html", ctx)


@router.get("/sidebar", response_class=HTMLResponse)
async def import_sidebar(request: Request, filter: str = "all"):
    """Colonne de gauche seule (changement de filtre)."""
    return templates.TemplateResponse(
        request, "import/_sidebar.html", _context(request, filter)
    )
