"""Routes SSE d'analyse et de correction structurelle (cleanup)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, StreamingResponse

from ...deps import is_master_request, templates
from .helpers import (
    _analysis_cache,
    _relative_from_root,
    _sse_complete,
    _sse_progress,
    _truncate_path,
)

router = APIRouter()


@router.get("/maintenance/cleanup")
async def run_cleanup_sse(request: Request):
    """SSE endpoint : analyse cleanup avec progression par phase."""
    container = request.app.state.container
    settings = container.config()
    is_local = is_master_request(request)

    phases_info = [
        "Construction de l'index des fichiers",
        "Détection des symlinks cassés",
        "Recherche des symlinks mal placés",
        "Détection des doublons",
        "Détection des doublons cross-genre",
        "Vérification des répertoires surdimensionnés",
        "Recherche des répertoires vides",
    ]

    async def event_stream():
        yield _sse_progress(1, len(phases_info), phases_info[0])

        repair_svc = container.repair_service(
            storage_dir=settings.storage_dir,
            video_dir=settings.video_dir,
            trash_dir=settings.storage_dir / ".trash",
        )
        await asyncio.to_thread(repair_svc.build_file_index)

        cleanup_svc = container.cleanup_service(repair_service=repair_svc)
        video_dir = settings.video_dir
        max_per_dir = settings.max_files_per_subdir

        yield _sse_progress(2, len(phases_info), phases_info[1])
        broken_raw = await asyncio.to_thread(
            cleanup_svc._scan_broken_symlinks, video_dir
        )

        yield _sse_progress(3, len(phases_info), phases_info[2])
        misplaced_result = await asyncio.to_thread(
            cleanup_svc._scan_misplaced_symlinks, video_dir
        )
        if isinstance(misplaced_result, tuple):
            misplaced_raw, _ = misplaced_result
        else:
            misplaced_raw = misplaced_result

        yield _sse_progress(4, len(phases_info), phases_info[3])
        duplicates_raw = await asyncio.to_thread(
            cleanup_svc._scan_duplicate_symlinks, video_dir
        )

        yield _sse_progress(5, len(phases_info), phases_info[4])
        cross_genre_raw = await asyncio.to_thread(
            cleanup_svc._scan_cross_genre_duplicates, video_dir
        )

        yield _sse_progress(6, len(phases_info), phases_info[5])
        oversized_raw = await asyncio.to_thread(
            cleanup_svc._scan_oversized_dirs, video_dir, max_per_dir
        )

        yield _sse_progress(7, len(phases_info), phases_info[6])
        empty_raw = await asyncio.to_thread(cleanup_svc._scan_empty_dirs, video_dir)

        _analysis_cache["cleanup_report"] = {
            "broken": broken_raw,
            "misplaced": misplaced_raw,
            "duplicates": duplicates_raw,
            "cross_genre": cross_genre_raw,
            "oversized": oversized_raw,
            "empty": empty_raw,
            "repair_svc": repair_svc,
            "cleanup_svc": cleanup_svc,
        }

        has_issues = bool(
            broken_raw
            or misplaced_raw
            or duplicates_raw
            or cross_genre_raw
            or oversized_raw
            or empty_raw
        )
        total_issues = (
            len(broken_raw)
            + len(misplaced_raw)
            + len(duplicates_raw)
            + len(cross_genre_raw)
            + len(oversized_raw)
            + len(empty_raw)
        )

        broken = [
            {
                "path": _relative_from_root(b.symlink_path),
                "full_path": str(b.symlink_path),
                "score": f"{b.candidate_score:.0f}" if b.best_candidate else None,
                "candidate": _relative_from_root(b.best_candidate)
                if b.best_candidate
                else None,
            }
            for b in broken_raw
        ]
        misplaced = [
            {
                "path": _relative_from_root(m.symlink_path),
                "title": m.media_title or _truncate_path(m.symlink_path, 1),
                "current": _relative_from_root(m.current_dir),
                "expected": _relative_from_root(m.expected_dir),
            }
            for m in misplaced_raw
        ]
        duplicates = [
            {
                "target": _relative_from_root(d.target_path),
                "keep": _relative_from_root(d.keep),
                "remove": [_relative_from_root(r) for r in d.remove],
                "remove_count": len(d.remove),
            }
            for d in duplicates_raw
        ]
        cross_genre = [
            {
                "keep": _relative_from_root(cg.keep),
                "keep_genre": cg.keep_genre,
                "remove": [
                    {"path": _relative_from_root(r), "genre": g}
                    for r, g in zip(cg.remove, cg.remove_genres)
                ],
                "remove_count": len(cg.remove),
            }
            for cg in cross_genre_raw
        ]
        oversized = [
            {
                "path": _relative_from_root(o.parent_dir),
                "count": o.current_count,
                "max": o.max_allowed,
            }
            for o in oversized_raw
        ]
        empty = [{"path": _relative_from_root(e)} for e in empty_raw]

        html = templates.env.get_template("maintenance/_cleanup_results.html").render(
            has_issues=has_issues,
            total_issues=total_issues,
            broken=broken,
            misplaced=misplaced,
            duplicates=duplicates,
            cross_genre=cross_genre,
            oversized=oversized,
            empty=empty,
            broken_total=len(broken_raw),
            misplaced_total=len(misplaced_raw),
            duplicates_total=len(duplicates_raw),
            cross_genre_total=len(cross_genre_raw),
            oversized_total=len(oversized_raw),
            empty_total=len(empty_raw),
            is_local=is_local,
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


def _run_cleanup_fix(container, settings):
    """Exécute les phases correctives du cleanup (sync, pour asyncio.to_thread)."""
    from ....services.cleanup.dataclasses import CleanupReport, CleanupResult

    cached = _analysis_cache.pop("cleanup_report", None)
    if cached:
        cleanup_svc = cached["cleanup_svc"]
        report = CleanupReport(
            video_dir=settings.video_dir,
            broken_symlinks=cached["broken"],
            misplaced_symlinks=cached["misplaced"],
            duplicate_symlinks=cached["duplicates"],
            cross_genre_duplicates=cached.get("cross_genre", []),
            oversized_dirs=cached["oversized"],
            empty_dirs=cached["empty"],
        )
    else:
        repair_svc = container.repair_service(
            storage_dir=settings.storage_dir,
            video_dir=settings.video_dir,
            trash_dir=settings.storage_dir / ".trash",
        )
        repair_svc.build_file_index()
        cleanup_svc = container.cleanup_service(repair_service=repair_svc)
        video_dir = settings.video_dir
        max_per_dir = settings.max_files_per_subdir
        report = cleanup_svc.analyze(video_dir, max_per_dir=max_per_dir)

    results = {}
    total_result = CleanupResult()

    if report.broken_symlinks:
        repairable = [
            b
            for b in report.broken_symlinks
            if b.best_candidate and b.candidate_score >= 90.0
        ]
        unrepairable = [
            b
            for b in report.broken_symlinks
            if b.best_candidate is None or b.candidate_score < 90.0
        ]

        if repairable:
            r = cleanup_svc.repair_broken_symlinks(repairable, min_score=90.0)
            total_result.repaired_symlinks += r.repaired_symlinks
            total_result.failed_repairs += r.failed_repairs
            total_result.errors.extend(r.errors)
            results["repaired"] = [
                {
                    "path": _relative_from_root(b.symlink_path),
                    "target": _relative_from_root(b.best_candidate),
                }
                for b in repairable
                if b.best_candidate
            ]

        if unrepairable:
            r = cleanup_svc.delete_broken_symlinks(unrepairable)
            total_result.broken_symlinks_deleted += r.broken_symlinks_deleted
            total_result.errors.extend(r.errors)
            results["deleted_broken"] = [
                {"path": _relative_from_root(b.symlink_path)} for b in unrepairable
            ]

    if report.misplaced_symlinks:
        r = cleanup_svc.fix_misplaced_symlinks(report.misplaced_symlinks)
        total_result.moved_symlinks += r.moved_symlinks
        total_result.errors.extend(r.errors)
        results["moved"] = [
            {
                "path": _relative_from_root(m.symlink_path),
                "from": _relative_from_root(m.current_dir),
                "to": _relative_from_root(m.expected_dir),
            }
            for m in report.misplaced_symlinks
        ]

    if report.duplicate_symlinks:
        r = cleanup_svc.fix_duplicate_symlinks(report.duplicate_symlinks)
        total_result.duplicate_symlinks_removed += r.duplicate_symlinks_removed
        total_result.errors.extend(r.errors)
        dup_details = []
        for d in report.duplicate_symlinks:
            for link in d.remove:
                dup_details.append(
                    {
                        "path": _relative_from_root(link),
                        "kept": _relative_from_root(d.keep),
                    }
                )
        results["duplicates_removed"] = dup_details

    if report.cross_genre_duplicates:
        r = cleanup_svc.fix_cross_genre_duplicates(report.cross_genre_duplicates)
        total_result.cross_genre_removed += r.cross_genre_removed
        total_result.errors.extend(r.errors)
        cg_details = []
        for cg in report.cross_genre_duplicates:
            for link, genre in zip(cg.remove, cg.remove_genres):
                cg_details.append(
                    {
                        "path": _relative_from_root(link),
                        "genre": genre,
                        "kept": _relative_from_root(cg.keep),
                        "kept_genre": cg.keep_genre,
                    }
                )
        results["cross_genre_removed"] = cg_details

    if report.oversized_dirs:
        r = cleanup_svc.subdivide_oversized_dirs(report.oversized_dirs)
        total_result.subdivisions_created += r.subdivisions_created
        total_result.symlinks_redistributed += r.symlinks_redistributed
        total_result.errors.extend(r.errors)
        results["subdivided"] = [
            {
                "path": _relative_from_root(p.parent_dir),
                "count": p.current_count,
            }
            for p in report.oversized_dirs
        ]

    if report.empty_dirs:
        r = cleanup_svc.clean_empty_dirs(report.empty_dirs)
        total_result.empty_dirs_removed += r.empty_dirs_removed
        total_result.errors.extend(r.errors)
        results["empty_removed"] = [
            {"path": _relative_from_root(d)} for d in report.empty_dirs
        ]

    return total_result, results


@router.get("/maintenance/cleanup/fix")
async def run_cleanup_fix_sse(request: Request):
    """SSE endpoint : exécute les corrections cleanup avec progression."""
    if not is_master_request(request):
        return HTMLResponse(
            "<p>Corrections autorisees uniquement depuis la machine maitre.</p>",
            status_code=403,
        )

    container = request.app.state.container
    settings = container.config()

    fix_phases = [
        "Analyse et reparation des symlinks casses",
        "Suppression des symlinks irreparables",
        "Deplacement des symlinks mal places",
        "Suppression des doublons",
        "Subdivision des repertoires surdimensionnes",
        "Nettoyage des repertoires vides",
    ]

    async def event_stream():
        for i, label in enumerate(fix_phases, 1):
            yield _sse_progress(i, len(fix_phases), label)
            if i == 1:
                total_result, details = await asyncio.to_thread(
                    _run_cleanup_fix, container, settings
                )
            else:
                await asyncio.sleep(0.05)

        html = templates.env.get_template(
            "maintenance/_cleanup_fix_results.html"
        ).render(
            result=total_result,
            details=details,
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
