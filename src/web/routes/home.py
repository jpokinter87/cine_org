"""
Route de la page d'accueil orientée « Salon ».

Affiche pour le spectateur actif :
- Reprendre la lecture (films et épisodes en cours)
- Ma liste « À voir »
- Ajouts récents de la vidéothèque
- Bandeau d'administration discret (machine maître uniquement)
"""

from __future__ import annotations

import random
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Request
from sqlalchemy import func
from sqlmodel import select

from ...infrastructure.persistence.database import session_scope
from ...infrastructure.persistence.models import (
    EpisodeModel,
    MovieModel,
    PendingValidationModel,
    SeriesModel,
)
from ...services import viewer_state
from ..deps import templates
from ..viewer import get_current_viewer
from .library.helpers import _best_rating, _effective_poster_url

router = APIRouter()

_HOME_SHELF_COOKIE = "cineorg_home_shelf"
_HOME_SHELF_COOKIE_MAX_AGE = 60 * 60 * 24 * 365  # 1 an
_VALID_SHELVES = ("recent", "releases", "surprise", "resume")
_HOME_SHELF_LIMIT = 10  # 2 rangées complètes de 5 jaquettes sans scroll


def _build_in_progress(session, viewer: str, limit: int = 8) -> list[dict]:
    """Résout films/épisodes en cours (position >= 30s) et séries entamées (« À suivre »)."""
    states = viewer_state.list_in_progress(session, viewer, limit=limit)

    movie_ids = [s.entity_id for s in states if s.entity_type == "movie"]
    ep_ids = [s.entity_id for s in states if s.entity_type == "episode"]

    movies_by_id = (
        {
            m.id: m
            for m in session.exec(
                select(MovieModel).where(MovieModel.id.in_(movie_ids))
            ).all()
        }
        if movie_ids
        else {}
    )
    eps_by_id = (
        {
            e.id: e
            for e in session.exec(
                select(EpisodeModel).where(EpisodeModel.id.in_(ep_ids))
            ).all()
        }
        if ep_ids
        else {}
    )
    in_progress_series_ids = {
        e.series_id for e in eps_by_id.values() if e.series_id is not None
    }

    up_next_list = viewer_state.list_up_next_series(
        session,
        viewer,
        exclude_series_ids=in_progress_series_ids,
        limit=limit,
    )
    all_series_ids = list(in_progress_series_ids | {u.series_id for u in up_next_list})
    series_by_id = (
        {
            ser.id: ser
            for ser in session.exec(
                select(SeriesModel).where(SeriesModel.id.in_(all_series_ids))
            ).all()
        }
        if all_series_ids
        else {}
    )

    items: list[dict] = []
    for st in states:
        dur = st.duration_seconds or 0
        pct = (
            min(100, max(0, int(round(100 * st.position_seconds / dur))))
            if dur > 0
            else 0
        )
        pos_label = viewer_state.format_timestamp(st.position_seconds)
        sort_ts = st.last_played_at or st.updated_at or datetime.min
        if st.entity_type == "movie":
            m = movies_by_id.get(st.entity_id)
            if not m:
                continue
            items.append(
                {
                    "type": "movie",
                    "id": m.id,
                    "title": m.title,
                    "subtitle": str(m.year) if m.year else "Film",
                    "href": f"/library/movies/{m.id}",
                    "play_url": f"/library/movies/{m.id}/play?resume=1",
                    "poster_url": _effective_poster_url(
                        m.poster_override, m.poster_path
                    ),
                    "pos_label": pos_label,
                    "progress_percent": pct,
                    "cta_label": "Reprendre",
                    "is_up_next": False,
                    "_sort_ts": sort_ts,
                }
            )
        elif st.entity_type == "episode":
            ep = eps_by_id.get(st.entity_id)
            if not ep:
                continue
            ser = series_by_id.get(ep.series_id)
            ep_code = f"S{ep.season_number:02d}E{ep.episode_number:02d}"
            items.append(
                {
                    "type": "episode",
                    "id": ep.id,
                    "title": ser.title if ser else ep.title,
                    "subtitle": f"{ep_code} · {ep.title}" if ep.title else ep_code,
                    "href": f"/library/series/{ep.series_id}",
                    "play_url": f"/library/episodes/{ep.id}/play?resume=1",
                    "poster_url": (
                        _effective_poster_url(ser.poster_override, ser.poster_path)
                        if ser
                        else None
                    ),
                    "pos_label": pos_label,
                    "progress_percent": pct,
                    "cta_label": "Reprendre",
                    "is_up_next": False,
                    "_sort_ts": sort_ts,
                }
            )

    for up in up_next_list:
        ser = series_by_id.get(up.series_id)
        if not ser:
            continue
        pct = (
            min(100, max(0, int(round(100 * up.watched_count / up.total_count))))
            if up.total_count > 0
            else 0
        )
        items.append(
            {
                "type": "series",
                "id": ser.id,
                "title": ser.title,
                "subtitle": (
                    f"{up.next_episode_code} · {up.next_episode_title}"
                    if up.next_episode_title
                    else up.next_episode_code
                ),
                "href": f"/library/series/{ser.id}",
                "play_url": f"/library/episodes/{up.next_episode_id}/play?resume=0",
                "poster_url": _effective_poster_url(
                    ser.poster_override, ser.poster_path
                ),
                "pos_label": f"{up.watched_count}/{up.total_count} · {up.next_episode_code}",
                "progress_percent": pct,
                "cta_label": f"Lancer {up.next_episode_code}",
                "is_up_next": True,
                "_sort_ts": up.last_activity_at or datetime.min,
            }
        )

    items.sort(key=lambda x: x["_sort_ts"], reverse=True)
    for item in items:
        item.pop("_sort_ts", None)
    return items[:limit]


def _build_watchlist(session, viewer: str, limit: int = 8) -> list[dict]:
    """Retourne jusqu'à `limit` titres de la liste « À voir » du spectateur."""
    movie_ids = list(viewer_state.get_watchlist_ids(session, viewer, "movie"))
    series_ids = list(viewer_state.get_watchlist_ids(session, viewer, "series"))
    items: list[dict] = []
    if movie_ids:
        for m in session.exec(
            select(MovieModel).where(MovieModel.id.in_(movie_ids))
        ).all():
            items.append(
                {
                    "type": "movie",
                    "id": m.id,
                    "title": m.title,
                    "year": m.year,
                    "href": f"/library/movies/{m.id}",
                    "poster_url": _effective_poster_url(
                        m.poster_override, m.poster_path
                    ),
                    "rating": _best_rating(m.vote_average, m.imdb_rating),
                }
            )
    if series_ids:
        for s in session.exec(
            select(SeriesModel).where(SeriesModel.id.in_(series_ids))
        ).all():
            items.append(
                {
                    "type": "series",
                    "id": s.id,
                    "title": s.title,
                    "year": s.year,
                    "href": f"/library/series/{s.id}",
                    "poster_url": _effective_poster_url(
                        s.poster_override, s.poster_path
                    ),
                    "rating": _best_rating(s.vote_average, s.imdb_rating),
                }
            )
    items.sort(key=lambda x: (x["rating"] or 0.0, x["title"].lower()), reverse=True)
    return items[:limit]


def _build_recent_additions(session, limit: int = _HOME_SHELF_LIMIT) -> list[dict]:
    """Retourne les derniers films et séries ajoutés à la vidéothèque."""
    recent_movies = session.exec(
        select(MovieModel)
        .order_by(MovieModel.created_at.desc(), MovieModel.id.desc())  # type: ignore[union-attr]
        .limit(limit)
    ).all()
    recent_series = session.exec(
        select(SeriesModel)
        .order_by(SeriesModel.created_at.desc(), SeriesModel.id.desc())  # type: ignore[union-attr]
        .limit(limit)
    ).all()

    combined: list[dict] = []
    for m in recent_movies:
        combined.append(
            {
                "type": "movie",
                "id": m.id,
                "title": m.title,
                "year": m.year,
                "href": f"/library/movies/{m.id}",
                "poster_url": _effective_poster_url(m.poster_override, m.poster_path),
                "rating": _best_rating(m.vote_average, m.imdb_rating),
                "created_at": m.created_at or datetime.min,
            }
        )
    for s in recent_series:
        combined.append(
            {
                "type": "series",
                "id": s.id,
                "title": s.title,
                "year": s.year,
                "href": f"/library/series/{s.id}",
                "poster_url": _effective_poster_url(s.poster_override, s.poster_path),
                "rating": _best_rating(s.vote_average, s.imdb_rating),
                "created_at": s.created_at or datetime.min,
            }
        )
    combined.sort(key=lambda x: (x["created_at"], x["id"] or 0), reverse=True)
    return combined[:limit]


def _build_recent_releases(session, limit: int = _HOME_SHELF_LIMIT) -> list[dict]:
    """Retourne les films et séries les plus récemment sortis (year DESC, note DESC)."""
    movies = session.exec(
        select(MovieModel)
        .where(MovieModel.year.is_not(None))  # type: ignore[union-attr]
        .order_by(MovieModel.year.desc(), MovieModel.id.desc())  # type: ignore[union-attr]
        .limit(limit * 2)
    ).all()
    series = session.exec(
        select(SeriesModel)
        .where(SeriesModel.year.is_not(None))  # type: ignore[union-attr]
        .order_by(SeriesModel.year.desc(), SeriesModel.id.desc())  # type: ignore[union-attr]
        .limit(limit * 2)
    ).all()

    combined: list[dict] = []
    for m in movies:
        combined.append(
            {
                "type": "movie",
                "id": m.id,
                "title": m.title,
                "year": m.year,
                "href": f"/library/movies/{m.id}",
                "poster_url": _effective_poster_url(m.poster_override, m.poster_path),
                "rating": _best_rating(m.vote_average, m.imdb_rating),
            }
        )
    for s in series:
        combined.append(
            {
                "type": "series",
                "id": s.id,
                "title": s.title,
                "year": s.year,
                "href": f"/library/series/{s.id}",
                "poster_url": _effective_poster_url(s.poster_override, s.poster_path),
                "rating": _best_rating(s.vote_average, s.imdb_rating),
            }
        )
    combined.sort(
        key=lambda x: (x["year"] or 0, x["rating"] or 0.0, x["id"] or 0),
        reverse=True,
    )
    return combined[:limit]


def _build_surprise_selection(
    session, viewer: str, limit: int = _HOME_SHELF_LIMIT
) -> list[dict]:
    """Sélection aléatoire de titres non encore vus par le spectateur actif."""
    watched_movies = viewer_state.get_watched_ids(session, viewer, "movie")
    watched_series = viewer_state.get_watched_ids(session, viewer, "series")

    all_movies = session.exec(select(MovieModel)).all()
    all_series = session.exec(select(SeriesModel)).all()

    unwatched_pool: list[dict] = []
    fallback_pool: list[dict] = []

    for m in all_movies:
        entry = {
            "type": "movie",
            "id": m.id,
            "title": m.title,
            "year": m.year,
            "href": f"/library/movies/{m.id}",
            "poster_url": _effective_poster_url(m.poster_override, m.poster_path),
            "rating": _best_rating(m.vote_average, m.imdb_rating),
        }
        fallback_pool.append(entry)
        if m.id not in watched_movies:
            unwatched_pool.append(entry)

    for s in all_series:
        entry = {
            "type": "series",
            "id": s.id,
            "title": s.title,
            "year": s.year,
            "href": f"/library/series/{s.id}",
            "poster_url": _effective_poster_url(s.poster_override, s.poster_path),
            "rating": _best_rating(s.vote_average, s.imdb_rating),
        }
        fallback_pool.append(entry)
        if s.id not in watched_series:
            unwatched_pool.append(entry)

    pool = unwatched_pool if unwatched_pool else fallback_pool
    if len(pool) <= limit:
        random.shuffle(pool)
        return pool
    return random.sample(pool, limit)


def _resolve_shelf(request: Request, shelf_param: Optional[str] = None) -> str:
    if shelf_param in _VALID_SHELVES:
        return shelf_param
    cookies = getattr(request, "cookies", None) or {}
    from_cookie = cookies.get(_HOME_SHELF_COOKIE)
    if from_cookie in _VALID_SHELVES:
        return from_cookie
    return "recent"


def _build_shelf_context(session, viewer: str, shelf: str) -> dict:
    in_progress = _build_in_progress(session, viewer, limit=_HOME_SHELF_LIMIT)
    resume_count = len(in_progress)

    if shelf == "releases":
        items = _build_recent_releases(session, limit=_HOME_SHELF_LIMIT)
        see_all_url = "/library/?sort=year&order=desc"
        see_all_label = "Tout voir →"
    elif shelf == "surprise":
        items = _build_surprise_selection(session, viewer, limit=_HOME_SHELF_LIMIT)
        see_all_url = "/library/suggest"
        see_all_label = "Affiner →"
    elif shelf == "resume":
        items = in_progress
        see_all_url = ""
        see_all_label = ""
    else:
        shelf = "recent"
        items = _build_recent_additions(session, limit=_HOME_SHELF_LIMIT)
        see_all_url = "/library/?sort=created_at&order=desc"
        see_all_label = "Tout voir →"

    return {
        "shelf": shelf,
        "shelf_items": items,
        "shelf_see_all_url": see_all_url,
        "shelf_see_all_label": see_all_label,
        "resume_count": resume_count,
    }


@router.get("/")
async def home(request: Request, shelf: Optional[str] = None):
    """Page d'accueil orientée Salon avec vitrine 4 onglets (dont Lectures en cours)."""
    viewer = get_current_viewer(request)
    active_shelf = _resolve_shelf(request, shelf)
    with session_scope() as session:
        movie_count = session.exec(select(func.count()).select_from(MovieModel)).one()
        series_count = session.exec(select(func.count()).select_from(SeriesModel)).one()
        episode_count = session.exec(
            select(func.count()).select_from(EpisodeModel)
        ).one()
        pending_count = session.exec(
            select(func.count())
            .select_from(PendingValidationModel)
            .where(PendingValidationModel.validation_status == "pending")
        ).one()
        watchlist_items = _build_watchlist(session, viewer, limit=8)
        shelf_ctx = _build_shelf_context(session, viewer, active_shelf)
        # Si l'onglet mémorisé était "resume" mais qu'il n'y a plus rien en cours,
        # revenir sur "recent" au chargement de l'accueil (sauf si demandé explicitement)
        if (
            shelf is None
            and active_shelf == "resume"
            and shelf_ctx["resume_count"] == 0
        ):
            shelf_ctx = _build_shelf_context(session, viewer, "recent")

    return templates.TemplateResponse(
        request,
        "home.html",
        {
            "viewer": viewer,
            "movie_count": movie_count,
            "series_count": series_count,
            "episode_count": episode_count,
            "pending_count": pending_count,
            "watchlist_items": watchlist_items,
            **shelf_ctx,
        },
    )


@router.get("/home-shelf")
async def home_shelf(request: Request, shelf: Optional[str] = None):
    """Fragment HTMX de la vitrine d'accueil (Ajouts / Sorties / Surprends-moi / En cours)."""
    viewer = get_current_viewer(request)
    chosen = _resolve_shelf(request, shelf)
    with session_scope() as session:
        shelf_ctx = _build_shelf_context(session, viewer, chosen)

    response = templates.TemplateResponse(request, "_home_shelf.html", shelf_ctx)
    if shelf in _VALID_SHELVES:
        response.set_cookie(
            key=_HOME_SHELF_COOKIE,
            value=chosen,
            max_age=_HOME_SHELF_COOKIE_MAX_AGE,
            samesite="lax",
            path="/",
        )
    return response
