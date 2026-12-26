"""Routes corbeille de la page maintenance (restauration et vidage)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from ...deps import is_master_request

router = APIRouter()


@router.post("/maintenance/trash/{trash_id}/restore", response_class=HTMLResponse)
async def maintenance_restore_trash(request: Request, trash_id: int):
    """Restaure un élément depuis la corbeille."""
    from ....infrastructure.persistence.database import session_scope
    from ....infrastructure.persistence.models import TrashModel
    from ....services.trash_service import restore_trash_item

    if not is_master_request(request):
        return HTMLResponse(
            '<div class="action-msg action-error">Restauration autorisee uniquement depuis la machine maitre.</div>',
            status_code=403,
        )

    with session_scope() as session:
        trash = session.get(TrashModel, trash_id)
        if not trash:
            return HTMLResponse(
                '<div class="action-msg action-error">Element introuvable.</div>',
                status_code=404,
            )

        restore_trash_item(session, trash)

    return HTMLResponse("")


@router.post("/maintenance/trash/empty", response_class=HTMLResponse)
async def maintenance_empty_trash(request: Request):
    """Vide définitivement la corbeille depuis la page maintenance."""
    from ....infrastructure.persistence.database import session_scope
    from ....services.trash_service import empty_trash_items

    if not is_master_request(request):
        return HTMLResponse(
            '<div class="action-msg action-error">Vidage autorise uniquement depuis la machine maitre.</div>',
            status_code=403,
        )

    container = request.app.state.container
    file_system = container.file_system()

    with session_scope() as session:
        deleted_files = empty_trash_items(session, file_system)

    response = HTMLResponse(
        '<div class="maint-trash-empty-state">'
        "Corbeille vidée — "
        f"{deleted_files} fichier(s) supprimé(s) définitivement."
        "</div>"
    )
    response.headers["HX-Trigger"] = "trashEmptied"
    return response
