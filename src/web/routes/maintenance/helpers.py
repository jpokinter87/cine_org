"""Utilitaires partagés et page principale de maintenance (/maintenance)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi import APIRouter, Request
from sqlmodel import Session, select

from ...deps import is_master_request, templates
from ....services.sandbox_service import SandboxService

router = APIRouter()

# Sous-dossiers du storage à analyser (films et séries uniquement)
_SCOPED_SUBDIRS = ("Films", "Series", "Documentaires")

# Cache en mémoire des résultats d'analyse (évite de rescanner 30K fichiers)
_analysis_cache: dict[str, object] = {}


def _pkg():
    """Retourne le package parent (compatibilité monkeypatch sur routes.maintenance)."""
    return sys.modules[__package__]


def _truncate_path(path: Path | str, segments: int = 3) -> str:
    """Tronque un chemin en ne gardant que les N derniers segments."""
    parts = Path(path).parts
    if len(parts) <= segments:
        return str(path)
    return ".../" + "/".join(parts[-segments:])


def _relative_from_root(path: Path | str) -> str:
    """Retourne le chemin relatif depuis Films/ ou Séries/ (inclus)."""
    parts = Path(path).parts
    for i, part in enumerate(parts):
        if part in _SCOPED_SUBDIRS:
            return "/".join(parts[i:])
    if len(parts) > 4:
        return ".../" + "/".join(parts[-4:])
    return str(path)


def _escape_json(s: str) -> str:
    """Échappe une chaîne pour inclusion dans du JSON SSE."""
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _sse_progress(phase: int, total: int, label: str) -> str:
    """Construit un événement SSE de progression."""
    data = json.dumps(
        {"phase": phase, "total": total, "label": label},
        ensure_ascii=False,
    )
    return f"event: progress\ndata: {data}\n\n"


def _sse_complete(html: str) -> str:
    """Construit un événement SSE de fin avec le HTML résultat."""
    return (
        f"event: complete\ndata: {json.dumps({'html': html}, ensure_ascii=False)}\n\n"
    )


def _get_sandbox_service(container, session=None) -> SandboxService:
    """Construit le SandboxService depuis le container.

    ``session`` alimente l'auditeur qui confronte chaque fichier du sandbox à
    la vidéothèque ; sans elle, aucune suppression n'est autorisée.
    """
    from ....infrastructure.persistence.database import get_engine
    from ....services.sandbox_audit import SandboxAuditor

    settings = container.config()
    sandbox_dir = settings.resolved_sandbox_dir

    if session is not None:
        auditor = SandboxAuditor(session, sandbox_dir).prime()
    else:
        own = Session(get_engine())
        try:
            auditor = SandboxAuditor(own, sandbox_dir).prime()
        finally:
            own.close()

    return container.sandbox_service(
        sandbox_dir=sandbox_dir,
        storage_dir=settings.storage_dir,
        downloads_dir=settings.downloads_dir,
        auditor=auditor,
    )


# Libellés et classes CSS des statuts d'audit du sandbox
_SANDBOX_STATUS_LABELS = {
    "replaced": (
        "Remplacé",
        "sandbox-badge-ok",
        "Une version vit dans la vidéothèque",
    ),
    "missing": (
        "Seule copie",
        "sandbox-badge-danger",
        "Aucun remplaçant en bibliothèque — suppression bloquée",
    ),
    "unknown": (
        "À vérifier",
        "sandbox-badge-warn",
        "Impossible de trancher automatiquement",
    ),
}


def _format_size(size_bytes: int) -> str:
    """Formate une taille en octets en unité lisible."""
    if size_bytes < 1024:
        return f"{size_bytes} o"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} Ko"
    if size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} Mo"
    return f"{size_bytes / (1024 * 1024 * 1024):.2f} Go"


def _sandbox_items(files) -> list[dict]:
    """Prépare les lignes du tableau sandbox pour le template."""
    items = []
    for f in files:
        label, css, hint = _SANDBOX_STATUS_LABELS.get(
            f.status, _SANDBOX_STATUS_LABELS["unknown"]
        )
        items.append(
            {
                "path": str(f.path),
                "name": f.name,
                "size": _format_size(f.size),
                "size_bytes": f.size,
                "modified": f.modified.strftime("%d/%m/%Y"),
                "original_path": _relative_from_root(f.original_path),
                "origin": f.origin,
                "status": f.status,
                "status_label": label,
                "status_class": css,
                "status_hint": hint,
                "purgeable": f.status == "replaced",
                "shares_inode": f.shares_inode,
                "reclaimable": _format_size(f.reclaimable_bytes),
                "reclaimable_bytes": f.reclaimable_bytes,
                "replacement_path": _relative_from_root(f.replacement_path)
                if f.replacement_path
                else None,
            }
        )
    return items


def _sandbox_context(files, flash_message: str | None = None) -> dict:
    """Construit le contexte complet de la section sandbox."""
    items = _sandbox_items(files)
    return {
        "sandbox_items": items,
        "sandbox_count": len(items),
        "sandbox_total_size": _format_size(sum(f.size for f in files)),
        "sandbox_reclaimable": _format_size(
            sum(f.reclaimable_bytes for f in files if f.status == "replaced")
        ),
        "sandbox_purgeable_count": sum(1 for f in files if f.status == "replaced"),
        "sandbox_blocked_count": sum(1 for f in files if f.status != "replaced"),
        "sandbox_unknown_count": sum(1 for f in files if f.status == "unknown"),
        "flash_message": flash_message,
    }


def _delete_message(report) -> str:
    """Résume une suppression : volume libéré et fichiers épargnés."""
    message = (
        f"{report.deleted} fichier(s) supprimé(s) — "
        f"{_format_size(report.reclaimed_bytes)} libéré(s)."
    )
    if report.refused:
        motifs = sorted({motif for _, motif in report.refused})
        message += f" {len(report.refused)} épargné(s) : {', '.join(motifs)}."
    return message


def _sandbox_section_html(sandbox_svc, message: str) -> str:
    """Rend la section sandbox à jour après une action."""
    return templates.env.get_template("maintenance/_sandbox_section.html").render(
        is_local=True,
        **_sandbox_context(sandbox_svc.list_sandboxed(), message),
    )


@router.get("/maintenance")
async def maintenance_page(request: Request):
    """Page principale de maintenance avec section corbeille et sandbox."""
    from ....infrastructure.persistence.database import session_scope
    from ....infrastructure.persistence.models import TrashModel

    container = request.app.state.container
    is_local = is_master_request(request)

    with session_scope() as session:
        items_raw = session.exec(
            select(TrashModel).order_by(TrashModel.deleted_at.desc())
        ).all()

        trash_items = []
        episode_counts: dict[int, int] = {}
        for t in items_raw:
            if t.entity_type == "episode":
                meta = t.entity_metadata
                series_trash_id = meta.get("_series_trash_id")
                if series_trash_id:
                    episode_counts[series_trash_id] = (
                        episode_counts.get(series_trash_id, 0) + 1
                    )
                continue
            meta = t.entity_metadata
            trash_items.append(
                {
                    "id": t.id,
                    "entity_type": t.entity_type,
                    "title": meta.get("title", "Sans titre"),
                    "year": meta.get("year"),
                    "deleted_at": t.deleted_at,
                }
            )

        for item in trash_items:
            if item["entity_type"] == "series":
                item["episode_count"] = episode_counts.get(item["id"], 0)

    sandbox_svc = _pkg()._get_sandbox_service(container)
    sandboxed_files = sandbox_svc.list_sandboxed()
    sandbox_ctx = _sandbox_context(sandboxed_files)

    return templates.TemplateResponse(
        request,
        "maintenance/index.html",
        {
            "is_local": is_local,
            "trash_items": trash_items,
            "trash_count": len(trash_items),
            **sandbox_ctx,
        },
    )
