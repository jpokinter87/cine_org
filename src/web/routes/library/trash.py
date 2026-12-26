"""
Routes corbeille — consultation, restauration individuelle, vidage définitif.
"""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlmodel import select

from ....infrastructure.persistence.database import get_session
from ....infrastructure.persistence.models import TrashModel
from ....services.trash_service import empty_trash_items, restore_trash_item
from ...deps import is_master_request, templates

router = APIRouter()


def _parse_metadata(trash: TrashModel) -> dict:
    """Extrait les infos affichables depuis metadata_json."""
    meta = trash.entity_metadata
    return {
        "id": trash.id,
        "entity_type": trash.entity_type,
        "title": meta.get("title", "Sans titre"),
        "year": meta.get("year"),
        "poster_path": meta.get("poster_path"),
        "file_path": meta.get("file_path"),
        "deleted_at": trash.deleted_at,
        "original_id": trash.original_id,
    }


@router.get("/trash")
async def trash_index(request: Request):
    """Page de la corbeille — liste des éléments supprimés."""
    is_local = is_master_request(request)

    session = next(get_session())
    try:
        items_raw = session.exec(
            select(TrashModel).order_by(TrashModel.deleted_at.desc())
        ).all()

        # Filtrer : ne pas afficher les épisodes individuels (affichés via la série)
        items = []
        for t in items_raw:
            if t.entity_type == "episode":
                continue
            items.append(_parse_metadata(t))

        # Compter les épisodes par série en corbeille
        episode_counts: dict[int, int] = {}
        for t in items_raw:
            if t.entity_type == "episode":
                meta = t.entity_metadata
                series_trash_id = meta.get("_series_trash_id")
                if series_trash_id:
                    episode_counts[series_trash_id] = (
                        episode_counts.get(series_trash_id, 0) + 1
                    )

        for item in items:
            if item["entity_type"] == "series":
                item["episode_count"] = episode_counts.get(item["id"], 0)

    finally:
        session.close()

    context = {
        "items": items,
        "total_items": len(items),
        "is_local": is_local,
    }

    return templates.TemplateResponse(request, "library/trash.html", context)


@router.post("/trash/{trash_id}/restore", response_class=HTMLResponse)
async def restore_item(request: Request, trash_id: int):
    """Restaure un élément depuis la corbeille vers la bibliothèque.

    Recrée les modèles DB. Les symlinks vidéo devront être recréés
    via repair-links ou cleanup si nécessaire.
    """
    if not is_master_request(request):
        return HTMLResponse(
            '<div class="action-msg action-error">Restauration autorisée uniquement depuis la machine maître.</div>',
            status_code=403,
        )

    session = next(get_session())

    try:
        trash = session.get(TrashModel, trash_id)
        if not trash:
            return HTMLResponse(
                '<div class="action-msg action-error">Élément introuvable.</div>',
                status_code=404,
            )

        restore_trash_item(session, trash)

    finally:
        session.close()

    response = HTMLResponse(
        '<div class="action-msg action-success">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        'width="18" height="18"><polyline points="20 6 9 17 4 12"/></svg>'
        "Élément restauré."
        "</div>"
    )
    response.headers["HX-Redirect"] = "/library/trash"
    return response


@router.post("/trash/empty", response_class=HTMLResponse)
async def empty_trash(request: Request):
    """Vide définitivement la corbeille — suppression physique des fichiers storage."""
    if not is_master_request(request):
        return HTMLResponse(
            '<div class="action-msg action-error">Vidage autorisé uniquement depuis la machine maître.</div>',
            status_code=403,
        )

    session = next(get_session())
    container = request.app.state.container
    file_system = container.file_system()

    try:
        deleted_files = empty_trash_items(session, file_system)

    finally:
        session.close()

    response = HTMLResponse(
        '<div class="action-msg action-success">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        'width="18" height="18"><polyline points="20 6 9 17 4 12"/></svg>'
        f"Corbeille vidée ({deleted_files} fichier(s) supprimé(s))."
        "</div>"
    )
    response.headers["HX-Redirect"] = "/library/trash"
    return response
