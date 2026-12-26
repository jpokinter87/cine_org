"""Routes sandbox de la page maintenance (isolation, suppression, réinjection)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from ...deps import is_master_request, templates
from .helpers import (
    _analysis_cache,
    _delete_message,
    _pkg,
    _sandbox_context,
    _sandbox_section_html,
    _sse_complete,
    _sse_progress,
)

router = APIRouter()


@router.get("/maintenance/sandbox/move-orphans")
async def sandbox_move_orphans_sse(request: Request):
    """SSE endpoint : déplace les fichiers orphelins vers le sandbox avec progression."""
    if not is_master_request(request):
        return HTMLResponse(
            "<p>Action autorisee uniquement depuis la machine maitre.</p>",
            status_code=403,
        )

    container = request.app.state.container

    cached_orphans = _analysis_cache.get("check_orphans", [])
    if not cached_orphans:

        async def empty_stream():
            html = "<div class=\"sandbox-msg sandbox-msg-warn\">Aucun orphelin en cache. Lancez d'abord l'analyse d'intégrité.</div>"
            yield _sse_complete(html)

        return StreamingResponse(
            empty_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    orphan_paths = [issue.path for issue in cached_orphans]
    total = len(orphan_paths)
    sandbox_svc = _pkg()._get_sandbox_service(container)

    batch_size = 10

    async def event_stream():
        moved_count = 0
        yield _sse_progress(0, total, "Démarrage...")

        for i in range(0, total, batch_size):
            batch = orphan_paths[i : i + batch_size]
            moved = await asyncio.to_thread(sandbox_svc.sandbox_orphans, batch)
            moved_count += moved
            yield _sse_progress(
                min(i + batch_size, total),
                total,
                f"{moved_count} fichier(s) déplacé(s)",
            )

        _analysis_cache.pop("check_orphans", None)

        sandboxed = sandbox_svc.list_sandboxed()
        html = templates.env.get_template("maintenance/_sandbox_section.html").render(
            is_local=True,
            **_sandbox_context(
                sandboxed, f"{moved_count} fichier(s) déplacé(s) vers le sandbox."
            ),
        )
        yield _sse_complete(html)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/maintenance/sandbox/delete", response_class=HTMLResponse)
async def sandbox_delete(request: Request):
    """Supprime définitivement les fichiers sélectionnés du sandbox."""
    if not is_master_request(request):
        return HTMLResponse(
            '<div class="action-msg action-error">Action autorisee uniquement depuis la machine maitre.</div>',
            status_code=403,
        )

    container = request.app.state.container
    form = await request.form()
    selected = form.getlist("selected")
    if not selected:
        return HTMLResponse(
            '<div class="sandbox-msg sandbox-msg-warn">Aucun fichier selectionne.</div>'
        )

    paths = [Path(p) for p in selected]
    allow_unknown = form.get("allow_unknown") in ("1", "on", "true")
    sandbox_svc = _pkg()._get_sandbox_service(container)
    report = await asyncio.to_thread(sandbox_svc.delete_files, paths, allow_unknown)

    return HTMLResponse(_sandbox_section_html(sandbox_svc, _delete_message(report)))


@router.post("/maintenance/sandbox/delete-start", response_class=HTMLResponse)
async def sandbox_delete_start(request: Request):
    """Mémorise la sélection à purger, exécutée ensuite par le flux SSE."""
    if not is_master_request(request):
        return HTMLResponse(
            '<div class="action-msg action-error">Action autorisee uniquement depuis la machine maitre.</div>',
            status_code=403,
        )

    form = await request.form()
    _analysis_cache["sandbox_delete"] = {
        "paths": [Path(p) for p in form.getlist("selected")],
        "allow_unknown": form.get("allow_unknown") in ("1", "on", "true"),
    }
    return HTMLResponse("", status_code=204)


@router.get("/maintenance/sandbox/delete-progress")
async def sandbox_delete_progress(request: Request):
    """Exécute la purge en diffusant la progression (SSE)."""
    if not is_master_request(request):
        return HTMLResponse(
            "<p>Action autorisee uniquement depuis la machine maitre.</p>",
            status_code=403,
        )

    container = request.app.state.container
    pending = _analysis_cache.pop("sandbox_delete", None)

    if not pending or not pending["paths"]:

        async def empty_stream():
            yield _sse_complete(
                '<div class="sandbox-msg sandbox-msg-warn">Aucun fichier sélectionné.</div>'
            )

        return StreamingResponse(
            empty_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    paths = pending["paths"]
    allow_unknown = pending["allow_unknown"]
    sandbox_svc = _pkg()._get_sandbox_service(container)
    total = len(paths)

    async def event_stream():
        queue: asyncio.Queue = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def on_progress(done: int, count: int, filename: str) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, (done, count, filename))

        task = asyncio.create_task(
            asyncio.to_thread(
                sandbox_svc.delete_files, paths, allow_unknown, on_progress
            )
        )

        yield _sse_progress(0, total, "Démarrage…")
        while not task.done() or not queue.empty():
            try:
                done, count, filename = await asyncio.wait_for(queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            yield _sse_progress(done, count, filename)

        report = await task
        yield _sse_complete(_sandbox_section_html(sandbox_svc, _delete_message(report)))

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/maintenance/sandbox/reinject", response_class=HTMLResponse)
async def sandbox_reinject(request: Request):
    """Réinjecte les fichiers sélectionnés dans le répertoire downloads."""
    if not is_master_request(request):
        return HTMLResponse(
            '<div class="action-msg action-error">Action autorisee uniquement depuis la machine maitre.</div>',
            status_code=403,
        )

    container = request.app.state.container
    form = await request.form()
    selected = form.getlist("selected")
    if not selected:
        return HTMLResponse(
            '<div class="sandbox-msg sandbox-msg-warn">Aucun fichier selectionne.</div>'
        )

    paths = [Path(p) for p in selected]
    sandbox_svc = _pkg()._get_sandbox_service(container)
    reinjected = await asyncio.to_thread(sandbox_svc.reinject_files, paths)

    sandboxed = sandbox_svc.list_sandboxed()
    html = templates.env.get_template("maintenance/_sandbox_section.html").render(
        is_local=True,
        **_sandbox_context(
            sandboxed,
            f"{reinjected} fichier(s) réinjecté(s) dans les téléchargements.",
        ),
    )
    return HTMLResponse(html)
