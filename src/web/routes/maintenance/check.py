"""Routes SSE de diagnostic d'intégrité, complétude, réparation symlinks et réconciliation DB."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from loguru import logger
from sqlmodel import Session, select

from ...deps import is_master_request, templates
from .helpers import (
    _SCOPED_SUBDIRS,
    _analysis_cache,
    _pkg,
    _relative_from_root,
    _sse_complete,
    _sse_progress,
)

router = APIRouter()


def _check_ghost_entries(checker):
    """Exécute la vérification des entrées fantômes (sync)."""
    from ....services.integrity import IntegrityReport

    report = IntegrityReport()
    checker._check_ghost_entries(report)
    return report.issues


def _build_symlink_target_index(video_dir: Path):
    """Construit l'index des cibles de symlinks dans video/."""
    from ....utils.constants import VIDEO_EXTENSIONS

    targets: set[str] = set()
    target_to_symlink: dict[str, Path] = {}

    if not video_dir or not video_dir.exists():
        return targets, target_to_symlink

    for entry in video_dir.rglob("*"):
        if entry.is_symlink():
            try:
                target = entry.resolve()
                if target.suffix.lower() in VIDEO_EXTENSIONS:
                    target_str = str(target)
                    targets.add(target_str)
                    target_to_symlink[target_str] = entry
            except OSError:
                continue
    return targets, target_to_symlink


def _check_orphan_files(storage_dir: Path, symlink_targets: set[str]):
    """Recherche les fichiers physiques non ciblés par un symlink dans video/."""
    from ....services.integrity import IntegrityIssue, IssueType
    from ....utils.constants import VIDEO_EXTENSIONS

    issues: list[IntegrityIssue] = []
    for subdir_name in _SCOPED_SUBDIRS:
        subdir = storage_dir / subdir_name
        if not subdir.exists():
            continue
        for video_file in subdir.rglob("*"):
            if video_file.is_dir() or video_file.is_symlink():
                continue
            if video_file.suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            if str(video_file) not in symlink_targets:
                issues.append(
                    IntegrityIssue(type=IssueType.ORPHAN_FILE, path=video_file)
                )
    return issues


def _check_broken_symlinks(checker):
    """Détecte les symlinks cassés dans video/ (sync)."""
    from ....services.integrity import IntegrityIssue, IssueType

    issues: list[IntegrityIssue] = []
    if not checker._video_dir or not checker._video_dir.exists():
        return issues

    for subdir_name in _SCOPED_SUBDIRS:
        subdir = checker._video_dir / subdir_name
        if not subdir.exists():
            continue
        broken_links = checker._file_system.find_broken_links(subdir)
        for link in broken_links:
            try:
                original_target = link.readlink()
            except OSError:
                original_target = Path("<inconnu>")
            issues.append(
                IntegrityIssue(
                    type=IssueType.BROKEN_SYMLINK,
                    path=link,
                    details=str(original_target),
                )
            )
    return issues


def _known_symlinks() -> set[str]:
    """Symlinks portés par une fiche (film, version, partie ou épisode)."""
    from ....infrastructure.persistence.database import get_engine
    from ....infrastructure.persistence.models import (
        EpisodeModel,
        MovieModel,
        MoviePartModel,
        MovieVersionModel,
    )

    with Session(get_engine()) as session:
        return {
            link
            for model in (MovieModel, MovieVersionModel, MoviePartModel, EpisodeModel)
            for link in session.exec(select(model.symlink_path)).all()
            if link
        }


def _remove_stale_symlinks(links: list[Path]) -> tuple[int, list[str]]:
    """Supprime les symlinks résiduels encore cassés ; rend (nombre, erreurs)."""
    removed, errors = 0, []
    for link in links:
        try:
            if link.is_symlink() and not link.exists():
                link.unlink()
                removed += 1
        except OSError as e:
            errors.append(f"Suppression échouée {link} : {e}")
    return removed, errors


@router.get("/maintenance/check")
async def run_check_sse(request: Request):
    """SSE endpoint : diagnostic d'intégrité avec progression par phase."""
    container = request.app.state.container
    settings = container.config()
    is_local = is_master_request(request)

    checker = container.integrity_checker(
        storage_dir=settings.storage_dir,
        video_dir=settings.video_dir,
    )

    phases = [
        ("ghost", "Vérification des entrées fantômes"),
        ("index", "Indexation des symlinks vidéo"),
        ("orphan", "Recherche des fichiers orphelins (storage vs symlinks)"),
        ("symlinks", "Détection des symlinks cassés"),
    ]

    async def event_stream():
        all_issues = []

        yield _sse_progress(1, len(phases), phases[0][1])
        issues = await asyncio.to_thread(_pkg()._check_ghost_entries, checker)
        all_issues.extend(issues)

        yield _sse_progress(2, len(phases), phases[1][1])
        symlink_targets, target_to_symlink = await asyncio.to_thread(
            _build_symlink_target_index, settings.video_dir
        )

        yield _sse_progress(3, len(phases), phases[2][1])
        issues = await asyncio.to_thread(
            _check_orphan_files, settings.storage_dir, symlink_targets
        )
        all_issues.extend(issues)

        yield _sse_progress(4, len(phases), phases[3][1])
        issues = await asyncio.to_thread(_check_broken_symlinks, checker)

        _ep_re = re.compile(
            r"^(.+?)\s*(?:\(\d{4}\)\s*)?-\s*(S\d{2}E\d{2})", re.IGNORECASE
        )
        _film_re = re.compile(r"^(.+?)\s*\((\d{4})\)")
        _scene_re = re.compile(r"^(.+?)[.\s](\d{4})[.\s]")

        def _stale_key(name: str) -> str | None:
            m = _ep_re.match(name)
            if m:
                title = re.sub(r"\s+", " ", m.group(1).strip()).lower()
                return f"{title}|{m.group(2).upper()}"
            m = _film_re.match(name)
            if m:
                return f"{m.group(1).strip().lower()}|{m.group(2)}"
            m = _scene_re.match(name)
            if m:
                title = m.group(1).replace(".", " ").strip().lower()
                return f"{title}|{m.group(2)}"
            return None

        working_keys: set[str] = set()
        for symlink_path in target_to_symlink.values():
            key = _stale_key(Path(symlink_path).name)
            if key:
                working_keys.add(key)

        known_links = await asyncio.to_thread(_known_symlinks)
        stale: list[Path] = []
        for issue in issues:
            broken_key = _stale_key(issue.path.name)
            if broken_key in working_keys and str(issue.path) not in known_links:
                stale.append(issue.path)
            else:
                all_issues.append(issue)

        ghost = [i for i in all_issues if i.type.value == "ghost_entry"]
        orphans = [i for i in all_issues if i.type.value == "orphan_file"]
        broken = [i for i in all_issues if i.type.value == "broken_symlink"]

        suggestions = []
        if ghost:
            suggestions.append(
                f"Pour {len(ghost)} entrée(s) fantôme(s) : "
                "vérifier si les fichiers ont été déplacés ou supprimés"
            )
        if orphans:
            suggestions.append(
                f"Pour {len(orphans)} fichier(s) orphelin(s) : "
                "fichiers dans storage/ non ciblés par un symlink dans video/"
            )
        if broken:
            suggestions.append(
                f"Pour {len(broken)} symlink(s) cassé(s) : "
                "<code>cineorg repair-links</code> pour les réparer"
            )
        if stale:
            suggestions.append(
                f"{len(stale)} symlink(s) résiduel(s) (un lien valide existe déjà) : "
                "« Réparer les symlinks » les supprime"
            )

        ghost_entries = [
            {
                "path": _relative_from_root(i.path),
                "full_path": str(i.path),
                "details": i.details,
            }
            for i in ghost
        ]

        orphan_branches: dict[str, list[dict]] = {}
        for i in orphans:
            parts = Path(i.path).parts
            branch = "Autre"
            for idx, part in enumerate(parts):
                if part in _SCOPED_SUBDIRS and idx + 1 < len(parts):
                    branch = f"{part}/{parts[idx + 1]}"
                    break
            orphan_branches.setdefault(branch, []).append(
                {"path": _relative_from_root(i.path), "full_path": str(i.path)}
            )
        orphan_branches_sorted = sorted(
            orphan_branches.items(), key=lambda x: len(x[1]), reverse=True
        )

        broken_symlinks = [
            {
                "path": _relative_from_root(i.path),
                "full_path": str(i.path),
                "details": i.details,
            }
            for i in broken
        ]

        _analysis_cache["check_ghost"] = ghost
        _analysis_cache["check_orphans"] = orphans
        _analysis_cache["check_broken"] = broken
        _analysis_cache["check_stale"] = stale
        _analysis_cache["check_symlink_index"] = target_to_symlink

        html = templates.env.get_template("maintenance/_check_results.html").render(
            has_issues=bool(all_issues or stale),
            total_issues=len(all_issues) + len(stale),
            ghost_entries=ghost_entries,
            orphan_branches=orphan_branches_sorted,
            broken_symlinks=broken_symlinks,
            ghost_total=len(ghost),
            orphan_total=len(orphans),
            broken_total=len(broken),
            stale_total=len(stale),
            suggestions=suggestions,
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


@router.get("/maintenance/completeness")
async def run_completeness_sse(request: Request):
    """SSE endpoint : vérification de complétude des séries (TVDB)."""
    from datetime import date

    from ....infrastructure.persistence.database import session_scope
    from ....infrastructure.persistence.models import SeriesModel
    from ....services.completeness.completeness_checker import (
        CompletenessChecker,
        check_series_model,
    )

    container = request.app.state.container
    tvdb_client = container.tvdb_client()
    checker = CompletenessChecker(tvdb_client)
    today = date.today()

    async def event_stream():
        with session_scope() as session:
            series_list = session.exec(select(SeriesModel)).all()
            total = len(series_list)
            tally = {"complete": 0, "incomplete": 0, "unverifiable": 0}

            yield _sse_progress(0, total, "Initialisation…")

            for i, series in enumerate(series_list):
                yield _sse_progress(i + 1, total, series.title)
                try:
                    verdict = await check_series_model(session, checker, series, today)
                except Exception as e:
                    logger.warning("Complétude : échec sur '{}' : {}", series.title, e)
                    verdict = "unverifiable"
                tally[verdict] = tally.get(verdict, 0) + 1

            html = (
                '<div class="maint-result-card">'
                "<h3>Vérification terminée</h3>"
                f"<p><strong>{tally['incomplete']}</strong> série(s) incomplète(s), "
                f"<strong>{tally['complete']}</strong> complète(s), "
                f"<strong>{tally['unverifiable']}</strong> non vérifiable(s).</p>"
                '<p><a href="/library/?type=series&missing_episodes=1'
                '&missing_seasons=1">'
                "Voir les séries incomplètes</a></p>"
                "</div>"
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


def _run_check_fix_symlinks(container, settings):
    """Répare les symlinks cassés détectés par l'intégrité (sync)."""
    from ....services.cleanup.dataclasses import CleanupResult

    repair_svc = container.repair_service(
        storage_dir=settings.storage_dir,
        video_dir=settings.video_dir,
        trash_dir=settings.storage_dir / ".trash",
    )
    repair_svc.build_file_index()

    cached_broken = _analysis_cache.pop("check_broken", None)
    if cached_broken is not None:
        scoped_broken = [issue.path for issue in cached_broken]
    else:
        all_broken = repair_svc.find_broken_symlinks()
        scoped_broken = [
            link
            for link in all_broken
            if any(
                f"/{sd}/" in str(link) or str(link).endswith(f"/{sd}")
                for sd in _SCOPED_SUBDIRS
            )
        ]

    result = CleanupResult()
    repaired_details = []
    skipped = 0
    stale_removed, errors = _remove_stale_symlinks(
        _analysis_cache.pop("check_stale", [])
    )
    result.errors.extend(errors)

    for link in scoped_broken:
        candidates = repair_svc.find_possible_targets(link)
        if not candidates or candidates[0][1] < 90.0:
            skipped += 1
            continue
        best_target, best_score = candidates[0]
        try:
            success = repair_svc.repair_symlink(link, best_target)
            if success:
                result.repaired_symlinks += 1
                repaired_details.append(
                    {
                        "path": _relative_from_root(link),
                        "target": _relative_from_root(best_target),
                        "score": f"{best_score:.0f}",
                    }
                )
            else:
                result.failed_repairs += 1
        except Exception as e:
            result.failed_repairs += 1
            result.errors.append(f"Reparation echouee {link}: {e}")

    return result, repaired_details, skipped, stale_removed


@router.get("/maintenance/check/fix-symlinks")
async def run_check_fix_symlinks_sse(request: Request):
    """SSE endpoint : répare les symlinks cassés détectés par l'intégrité."""
    if not is_master_request(request):
        return HTMLResponse(
            "<p>Corrections autorisees uniquement depuis la machine maitre.</p>",
            status_code=403,
        )

    container = request.app.state.container
    settings = container.config()

    async def event_stream():
        yield _sse_progress(1, 2, "Indexation et detection des symlinks casses")
        result, details, skipped, stale_removed = await asyncio.to_thread(
            _run_check_fix_symlinks, container, settings
        )
        yield _sse_progress(2, 2, "Reparation terminee")

        html = templates.env.get_template("maintenance/_check_fix_results.html").render(
            result=result,
            details=details,
            skipped=skipped,
            stale_removed=stale_removed,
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


def _run_purge_ghosts(container):
    """Supprime les entrées fantômes de la DB (sync)."""
    from ....infrastructure.persistence.database import get_engine
    from ....infrastructure.persistence.models import (
        PendingValidationModel,
        VideoFileModel,
    )

    cached = _analysis_cache.get("check_ghost", [])
    if not cached:
        return 0, []

    purged = []
    with Session(get_engine()) as session:
        for issue in cached:
            model = None
            if issue.details and issue.details.startswith("ID BDD: "):
                try:
                    db_id = int(issue.details.split(": ", 1)[1])
                    model = session.get(VideoFileModel, db_id)
                except (ValueError, IndexError):
                    pass

            if model is None:
                path_str = str(issue.path)
                stmt = select(VideoFileModel).where(VideoFileModel.path == path_str)
                model = session.exec(stmt).first()

            if model:
                pvs = session.exec(
                    select(PendingValidationModel).where(
                        PendingValidationModel.video_file_id == model.id
                    )
                ).all()
                for pv in pvs:
                    session.delete(pv)
                if pvs:
                    session.flush()
                session.delete(model)
                purged.append(_relative_from_root(issue.path))
        session.commit()

    _analysis_cache.pop("check_ghost", None)
    return len(purged), purged


@router.get("/maintenance/check/purge-ghosts")
async def purge_ghosts_sse(request: Request):
    """SSE endpoint : supprime les entrées fantômes de la DB."""
    if not is_master_request(request):
        return HTMLResponse(
            "<p>Corrections autorisees uniquement depuis la machine maitre.</p>",
            status_code=403,
        )

    container = request.app.state.container

    async def event_stream():
        yield _sse_progress(1, 1, "Suppression des entrees fantomes")
        count, details = await asyncio.to_thread(_run_purge_ghosts, container)

        html = templates.env.get_template("maintenance/_purge_results.html").render(
            action="entrees fantomes supprimees de la base",
            count=count,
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


def _run_purge_orphans():
    """Nettoie le cache des fichiers orphelins détectés."""
    cached = _analysis_cache.pop("check_orphans", None)
    if not cached:
        return 0, []
    return len(cached), []


def _ensure_symlink_path_columns():
    """Ajoute la colonne symlink_path aux tables movies et episodes si absente."""
    from sqlalchemy import text

    from ....infrastructure.persistence.database import get_engine

    engine = get_engine()
    with engine.connect() as conn:
        for table in ("movies", "episodes"):
            try:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN symlink_path TEXT"))
                conn.commit()
            except Exception:
                conn.rollback()


def _run_reconcile_db(dry_run: bool = True):
    """Réconcilie la DB avec l'index des symlinks (sync)."""
    from ....infrastructure.persistence.database import get_engine
    from ....infrastructure.persistence.models import (
        EpisodeModel,
        MovieModel,
        MoviePartModel,
        MovieVersionModel,
    )

    cached_index = _analysis_cache.get("check_symlink_index")
    if not cached_index:
        return (
            0,
            0,
            [],
            "Lancez d'abord l'analyse d'integrite pour indexer les symlinks.",
        )

    if not dry_run:
        _ensure_symlink_path_columns()

    movies_updated = 0
    episodes_updated = 0
    details = []

    with Session(get_engine()) as session:
        movie_paths: dict[str, tuple[type, int]] = {}
        for model_class in (MovieVersionModel, MoviePartModel, MovieModel):
            for row in session.exec(
                select(model_class.id, model_class.file_path).where(
                    model_class.file_path.is_not(None)  # type: ignore[union-attr]
                )
            ):
                movie_paths[row.file_path] = (model_class, row.id)

        episode_paths: dict[str, int] = {}
        for row in session.exec(
            select(EpisodeModel.id, EpisodeModel.file_path).where(
                EpisodeModel.file_path.is_not(None)  # type: ignore[union-attr]
            )
        ):
            episode_paths[row.file_path] = row.id

        for target_str, symlink_path in cached_index.items():
            symlink_str = str(symlink_path)

            if target_str in movie_paths:
                if dry_run:
                    details.append(
                        {
                            "type": "film",
                            "file": _relative_from_root(target_str),
                            "symlink": _relative_from_root(symlink_path),
                        }
                    )
                    movies_updated += 1
                else:
                    model = session.get(*movie_paths[target_str])
                    if model and model.symlink_path != symlink_str:
                        model.symlink_path = symlink_str
                        session.add(model)
                        movies_updated += 1
                        details.append(
                            {
                                "type": "film",
                                "file": _relative_from_root(target_str),
                                "symlink": _relative_from_root(symlink_path),
                            }
                        )

            elif target_str in episode_paths:
                if dry_run:
                    details.append(
                        {
                            "type": "episode",
                            "file": _relative_from_root(target_str),
                            "symlink": _relative_from_root(symlink_path),
                        }
                    )
                    episodes_updated += 1
                else:
                    model = session.get(EpisodeModel, episode_paths[target_str])
                    if model and model.symlink_path != symlink_str:
                        model.symlink_path = symlink_str
                        session.add(model)
                        episodes_updated += 1
                        details.append(
                            {
                                "type": "episode",
                                "file": _relative_from_root(target_str),
                                "symlink": _relative_from_root(symlink_path),
                            }
                        )

        if not dry_run:
            session.commit()

    return movies_updated, episodes_updated, details, None


@router.get("/maintenance/check/reconcile-db")
async def reconcile_db_sse(request: Request):
    """SSE endpoint : dry-run de la réconciliation DB (symlink_path)."""
    if not is_master_request(request):
        return HTMLResponse(
            "<p>Corrections autorisees uniquement depuis la machine maitre.</p>",
            status_code=403,
        )

    async def event_stream():
        yield _sse_progress(1, 1, "Reconciliation DB — analyse (dry-run)")
        movies, episodes, details, error = await asyncio.to_thread(
            _run_reconcile_db, True
        )

        html = templates.env.get_template("maintenance/_reconcile_results.html").render(
            dry_run=True,
            movies_count=movies,
            episodes_count=episodes,
            details=details,
            error=error,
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


@router.get("/maintenance/check/reconcile-db-apply")
async def reconcile_db_apply_sse(request: Request):
    """SSE endpoint : applique la réconciliation DB (symlink_path)."""
    if not is_master_request(request):
        return HTMLResponse(
            "<p>Corrections autorisees uniquement depuis la machine maitre.</p>",
            status_code=403,
        )

    async def event_stream():
        yield _sse_progress(1, 1, "Reconciliation DB — ecriture des symlink_path")
        movies, episodes, details, error = await asyncio.to_thread(
            _run_reconcile_db, False
        )

        html = templates.env.get_template("maintenance/_reconcile_results.html").render(
            dry_run=False,
            movies_count=movies,
            episodes_count=episodes,
            details=details,
            error=error,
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
