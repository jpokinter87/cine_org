"""
Route des collections/sagas — affiche les films groupés par collection TMDB.
"""

import math
from typing import Optional

from fastapi import APIRouter, Request
from sqlalchemy import func
from sqlmodel import select

from ....infrastructure.persistence.database import get_session
from ....infrastructure.persistence.models import MovieModel
from ....utils.helpers import title_sort_key
from ...deps import templates
from .helpers import _best_rating, _parse_genres, _poster_url

COLLECTIONS_PER_PAGE = 24

router = APIRouter()


@router.get("/collections")
async def collections_index(
    request: Request,
    q: Optional[str] = None,
    sort: str = "name",
    page: int = 1,
):
    """Page des collections/sagas avec leurs films."""
    session = next(get_session())
    try:
        # Récupérer toutes les collections distinctes (collection_id > 0) avec min/max année
        stmt = (
            select(
                MovieModel.collection_id,
                MovieModel.collection_name,
                func.count(MovieModel.id).label("movie_count"),
                func.min(MovieModel.year).label("min_year"),
                func.max(MovieModel.year).label("max_year"),
            )
            .where(MovieModel.collection_id > 0)
            .group_by(MovieModel.collection_id, MovieModel.collection_name)
        )

        rows = session.exec(stmt).all()

        collections = []
        for collection_id, collection_name, movie_count, min_year, max_year in rows:
            year_range = None
            if min_year and max_year:
                year_range = (
                    str(min_year) if min_year == max_year else f"{min_year}–{max_year}"
                )
            collections.append(
                {
                    "id": collection_id,
                    "name": collection_name or "Collection inconnue",
                    "count": movie_count,
                    "poster_url": None,
                    "year_range": year_range,
                }
            )

        # Filtre recherche
        if q:
            q_lower = q.lower()
            collections = [c for c in collections if q_lower in c["name"].lower()]

        # Tri
        total_collections = len(collections)
        if sort == "count":
            collections.sort(key=lambda c: (-c["count"], title_sort_key(c["name"])))
        else:  # name
            collections.sort(key=lambda c: title_sort_key(c["name"]))

        # Pagination
        total_pages = max(1, math.ceil(total_collections / COLLECTIONS_PER_PAGE))
        page = max(1, min(page, total_pages))
        start = (page - 1) * COLLECTIONS_PER_PAGE
        page_collections = collections[start : start + COLLECTIONS_PER_PAGE]

        # Charger le poster du premier film uniquement pour les collections de la page
        page_ids = [c["id"] for c in page_collections]
        if page_ids:
            poster_rows = session.exec(
                select(
                    MovieModel.collection_id,
                    MovieModel.poster_path,
                    MovieModel.year,
                )
                .where(MovieModel.collection_id.in_(page_ids))
                .order_by(MovieModel.collection_id, MovieModel.year)
            ).all()
            posters_by_col: dict[int, str | None] = {}
            for cid, poster_path, _year in poster_rows:
                if cid not in posters_by_col:
                    posters_by_col[cid] = _poster_url(poster_path)
            for col in page_collections:
                col["poster_url"] = posters_by_col.get(col["id"])

    finally:
        session.close()

    context = {
        "collections": page_collections,
        "total_collections": total_collections,
        "page": page,
        "total_pages": total_pages,
        "current_q": q or "",
        "current_sort": sort,
    }

    if request.headers.get("HX-Request"):
        response = templates.TemplateResponse(
            request, "library/collections/_content.html", context
        )
        response.headers["Vary"] = "HX-Request"
        return response

    response = templates.TemplateResponse(
        request, "library/collections/index.html", context
    )
    response.headers["Vary"] = "HX-Request"
    return response


@router.get("/collections/{collection_id}")
async def collection_detail(request: Request, collection_id: int):
    """Détail d'une collection avec tous ses films."""
    session = next(get_session())
    try:
        movies_models = session.exec(
            select(MovieModel)
            .where(MovieModel.collection_id == collection_id)
            .order_by(MovieModel.year)
        ).all()

        if not movies_models:
            return templates.TemplateResponse(
                request,
                "library/not_found.html",
                {"entity_type": "collection", "entity_id": collection_id},
                status_code=404,
            )

        collection_name = movies_models[0].collection_name or "Collection inconnue"

        items = []
        for m in movies_models:
            rating = _best_rating(m.vote_average, m.imdb_rating)
            items.append(
                {
                    "id": m.id,
                    "type": "movie",
                    "title": m.title,
                    "year": m.year,
                    "genres": _parse_genres(m.genres_json),
                    "poster_url": _poster_url(m.poster_path),
                    "rating": rating,
                    "rating_source": "IMDb" if m.imdb_rating is not None else "TMDB",
                    "watched": m.watched,
                }
            )

    finally:
        session.close()

    return templates.TemplateResponse(
        request,
        "library/collections/detail.html",
        {
            "collection_name": collection_name,
            "collection_id": collection_id,
            "items": items,
            "total_items": len(items),
            "total_pages": 1,
            "page": 1,
        },
    )
