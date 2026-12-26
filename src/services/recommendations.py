"""Suggestions croisées locales « Dans votre vidéothèque » (zéro appel API).

Calcule les films ou séries les plus proches dans la base locale en combinant
réalisateur/créateur, collection, casting et genres, pondérés par la note.
"""

from __future__ import annotations

import json
from typing import Iterable

from sqlmodel import Session, select

from src.infrastructure.persistence.models import MovieModel, SeriesModel

_MIN_SCORE = 1.5
_TMDB_POSTER_BASE = "https://image.tmdb.org/t/p/w300"


def _best_rating(vote_average: float | None, imdb_rating: float | None) -> float | None:
    if imdb_rating is not None:
        return imdb_rating
    return vote_average


def _effective_poster_url(
    poster_override: str | None, poster_path: str | None
) -> str | None:
    if poster_override:
        if poster_override.startswith(("http://", "https://")):
            return poster_override
        name = poster_override.rsplit("/", 1)[-1]
        return f"/library/metadata/posters/{name}"
    if not poster_path:
        return None
    if poster_path.startswith(("http://", "https://")):
        return poster_path
    return f"{_TMDB_POSTER_BASE}{poster_path}"


def _norm_tokens(items: Iterable[str]) -> set[str]:
    return {item.strip().lower() for item in items if item and item.strip()}


def _parse_str_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return (
            [str(x) for x in parsed if isinstance(x, str)]
            if isinstance(parsed, list)
            else []
        )
    except (ValueError, TypeError):
        return []


def _split_directors(director: str | None) -> set[str]:
    if not director:
        return set()
    return _norm_tokens(director.split(","))


def _score_candidate(
    *,
    target_directors: set[str],
    target_cast: set[str],
    target_genres: set[str],
    target_collection_id: int | None,
    cand_director: str | None,
    cand_cast: list[str],
    cand_genres: list[str],
    cand_collection_id: int | None,
    cand_rating: float | None,
) -> tuple[float, str]:
    score = 0.0
    reasons: list[str] = []

    if (
        target_collection_id
        and target_collection_id > 0
        and cand_collection_id == target_collection_id
    ):
        score += 4.0
        reasons.append("Même saga")

    cand_dirs = _split_directors(cand_director)
    shared_dirs = target_directors & cand_dirs
    if shared_dirs:
        score += 5.0
        # Conserver la casse d'origine du candidat
        first_dir = (cand_director or "").split(",")[0].strip()
        reasons.append(f"Par {first_dir}")

    shared_cast = target_cast & _norm_tokens(cand_cast)
    if shared_cast:
        score += 2.5 * min(len(shared_cast), 3)
        if not reasons:
            n = len(shared_cast)
            reasons.append(f"{n} acteur{'s' if n > 1 else ''} en commun")

    shared_genres = target_genres & _norm_tokens(cand_genres)
    if shared_genres:
        score += 1.5 * min(len(shared_genres), 3)
        if not reasons:
            n = len(shared_genres)
            reasons.append(f"{n} genre{'s' if n > 1 else ''} en commun")

    if score < _MIN_SCORE:
        return 0.0, ""

    if cand_rating:
        score += cand_rating / 10.0

    return score, reasons[0] if reasons else "Dans le même esprit"


def get_similar_movies(
    session: Session, movie: MovieModel, limit: int = 6
) -> list[dict]:
    """Retourne jusqu'à `limit` films similaires présents dans la base locale."""
    target_dirs = _split_directors(movie.director)
    target_cast = _norm_tokens(_parse_str_list(movie.cast_json))
    target_genres = _norm_tokens(_parse_str_list(movie.genres_json))
    target_coll = movie.collection_id

    if not (
        target_dirs or target_cast or target_genres or (target_coll and target_coll > 0)
    ):
        return []

    candidates = session.exec(select(MovieModel).where(MovieModel.id != movie.id)).all()

    scored: list[tuple[float, dict]] = []
    for cand in candidates:
        rating = _best_rating(cand.vote_average, cand.imdb_rating)
        sc, reason = _score_candidate(
            target_directors=target_dirs,
            target_cast=target_cast,
            target_genres=target_genres,
            target_collection_id=target_coll,
            cand_director=cand.director,
            cand_cast=_parse_str_list(cand.cast_json),
            cand_genres=_parse_str_list(cand.genres_json),
            cand_collection_id=cand.collection_id,
            cand_rating=rating,
        )
        if sc >= _MIN_SCORE:
            scored.append(
                (
                    sc,
                    {
                        "id": cand.id,
                        "type": "movie",
                        "title": cand.title,
                        "year": cand.year,
                        "href": f"/library/movies/{cand.id}",
                        "poster_url": _effective_poster_url(
                            cand.poster_override, cand.poster_path
                        ),
                        "rating": rating,
                        "reason": reason,
                    },
                )
            )

    scored.sort(key=lambda pair: (pair[0], pair[1]["rating"] or 0.0), reverse=True)
    return [item for _, item in scored[:limit]]


def get_similar_series(
    session: Session, series: SeriesModel, limit: int = 6
) -> list[dict]:
    """Retourne jusqu'à `limit` séries similaires présentes dans la base locale."""
    target_dirs = _split_directors(series.director)
    target_cast = _norm_tokens(_parse_str_list(series.cast_json))
    target_genres = _norm_tokens(_parse_str_list(series.genres_json))

    if not (target_dirs or target_cast or target_genres):
        return []

    candidates = session.exec(
        select(SeriesModel).where(SeriesModel.id != series.id)
    ).all()

    scored: list[tuple[float, dict]] = []
    for cand in candidates:
        rating = _best_rating(cand.vote_average, cand.imdb_rating)
        sc, reason = _score_candidate(
            target_directors=target_dirs,
            target_cast=target_cast,
            target_genres=target_genres,
            target_collection_id=None,
            cand_director=cand.director,
            cand_cast=_parse_str_list(cand.cast_json),
            cand_genres=_parse_str_list(cand.genres_json),
            cand_collection_id=None,
            cand_rating=rating,
        )
        if sc >= _MIN_SCORE:
            scored.append(
                (
                    sc,
                    {
                        "id": cand.id,
                        "type": "series",
                        "title": cand.title,
                        "year": cand.year,
                        "href": f"/library/series/{cand.id}",
                        "poster_url": _effective_poster_url(
                            cand.poster_override, cand.poster_path
                        ),
                        "rating": rating,
                        "reason": reason,
                    },
                )
            )

    scored.sort(key=lambda pair: (pair[0], pair[1]["rating"] or 0.0), reverse=True)
    return [item for _, item in scored[:limit]]
