"""
Route de la page d'accueil orientée « Salon ».

Affiche pour le spectateur actif :
- Reprendre la lecture (films et épisodes en cours)
- Ma liste « À voir »
- Ajouts récents de la vidéothèque
- Bandeau d'administration discret (machine maître uniquement)
"""

from __future__ import annotations

from datetime import datetime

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


def _build_in_progress(session, viewer: str, limit: int = 8) -> list[dict]:
    """Résout en batch les films/épisodes en cours de lecture du spectateur."""
    states = viewer_state.list_in_progress(session, viewer, limit=limit)
    if not states:
        return []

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
    series_ids = list({e.series_id for e in eps_by_id.values() if e.series_id})
    series_by_id = (
        {
            ser.id: ser
            for ser in session.exec(
                select(SeriesModel).where(SeriesModel.id.in_(series_ids))
            ).all()
        }
        if series_ids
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
                }
            )
    return items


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


def _build_recent_additions(session, limit: int = 12) -> list[dict]:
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


@router.get("/")
async def home(request: Request):
    """Page d'accueil orientée Salon avec reprise, watchlist et ajouts récents."""
    viewer = get_current_viewer(request)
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
        in_progress = _build_in_progress(session, viewer, limit=8)
        watchlist_items = _build_watchlist(session, viewer, limit=8)
        recent_items = _build_recent_additions(session, limit=12)

    return templates.TemplateResponse(
        request,
        "home.html",
        {
            "viewer": viewer,
            "movie_count": movie_count,
            "series_count": series_count,
            "episode_count": episode_count,
            "pending_count": pending_count,
            "in_progress": in_progress,
            "watchlist_items": watchlist_items,
            "recent_items": recent_items,
        },
    )


@router.get("/resume-section")
async def resume_section(request: Request):
    """Fragment HTMX de la section « Reprendre la lecture » (rafraîchi en temps réel)."""
    viewer = get_current_viewer(request)
    with session_scope() as session:
        in_progress = _build_in_progress(session, viewer, limit=8)
    return templates.TemplateResponse(
        request,
        "_resume_section.html",
        {"in_progress": in_progress},
    )
