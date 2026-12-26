"""Package des routes de maintenance (intégrité, nettoyage, corbeille, sandbox).

Assemble le routeur unique ``router`` et réexporte les symboles historiquement
importés depuis ``src.web.routes.maintenance`` pour garantir la rétrocompatibilité.
"""

from fastapi import APIRouter

from .check import (
    _build_symlink_target_index,
    _check_broken_symlinks,
    _check_ghost_entries,
    _check_orphan_files,
    _ensure_symlink_path_columns,
    _known_symlinks,
    _remove_stale_symlinks,
    _run_check_fix_symlinks,
    _run_purge_ghosts,
    _run_purge_orphans,
    _run_reconcile_db,
    purge_ghosts_sse,
    reconcile_db_apply_sse,
    reconcile_db_sse,
    router as check_router,
    run_check_fix_symlinks_sse,
    run_check_sse,
    run_completeness_sse,
)
from .cleanup import (
    _run_cleanup_fix,
    router as cleanup_router,
    run_cleanup_fix_sse,
    run_cleanup_sse,
)
from .helpers import (
    _SCOPED_SUBDIRS,
    _analysis_cache,
    _delete_message,
    _escape_json,
    _format_size,
    _get_sandbox_service,
    _relative_from_root,
    _sandbox_context,
    _sandbox_items,
    _sandbox_section_html,
    _sse_complete,
    _sse_progress,
    _truncate_path,
    maintenance_page,
    router as helpers_router,
)
from .sandbox import (
    router as sandbox_router,
    sandbox_delete,
    sandbox_delete_progress,
    sandbox_delete_start,
    sandbox_move_orphans_sse,
    sandbox_reinject,
)
from .trash import (
    maintenance_empty_trash,
    maintenance_restore_trash,
    router as trash_router,
)

router = APIRouter()
router.include_router(helpers_router)
router.include_router(check_router)
router.include_router(cleanup_router)
router.include_router(trash_router)
router.include_router(sandbox_router)

__all__ = [
    "router",
    "_SCOPED_SUBDIRS",
    "_analysis_cache",
    "_build_symlink_target_index",
    "_check_broken_symlinks",
    "_check_ghost_entries",
    "_check_orphan_files",
    "_delete_message",
    "_ensure_symlink_path_columns",
    "_escape_json",
    "_format_size",
    "_get_sandbox_service",
    "_known_symlinks",
    "_relative_from_root",
    "_remove_stale_symlinks",
    "_run_check_fix_symlinks",
    "_run_cleanup_fix",
    "_run_purge_ghosts",
    "_run_purge_orphans",
    "_run_reconcile_db",
    "_sandbox_context",
    "_sandbox_items",
    "_sandbox_section_html",
    "_sse_complete",
    "_sse_progress",
    "_truncate_path",
    "maintenance_empty_trash",
    "maintenance_page",
    "maintenance_restore_trash",
    "purge_ghosts_sse",
    "reconcile_db_apply_sse",
    "reconcile_db_sse",
    "run_check_fix_symlinks_sse",
    "run_check_sse",
    "run_cleanup_fix_sse",
    "run_cleanup_sse",
    "run_completeness_sse",
    "sandbox_delete",
    "sandbox_delete_progress",
    "sandbox_delete_start",
    "sandbox_move_orphans_sse",
    "sandbox_reinject",
]
