"""
Route de navigation de la bibliothèque — listing avec filtres et pagination.
"""

import json as _json
import math
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Request
from sqlalchemy import func
from sqlmodel import select

from ....infrastructure.persistence.database import session_scope
from ....infrastructure.persistence.models import MovieModel, SeriesModel
from ....services import viewer_state
from ....services.movie_versions import count_versions_by_movie
from ....utils.helpers import normalize_accents, title_sort_key
from ...deps import is_master_request, templates
from ...viewer import get_current_viewer
from .helpers import (
    ITEMS_PER_PAGE,
    _akas_table_exists,
    _matched_french_aliases,
    _best_rating,
    _genre_json_escaped,
    _parse_genres,
    _effective_poster_url,
    _resolution_label,
    _resolution_pixels,
    _title_search_filter,
)

# Normalisation des genres anglais/composés vers le français
_GENRE_NORMALIZE: dict[str, str | None] = {
    "Drama": "Drame",
    "Family": "Familial",
    "Fantasy": "Fantastique",
    "Mystery": "Mystère",
    "Action & Adventure": "Action",
    "War & Politics": "Guerre",
    "Science-Fiction & Fantastique": "Science-Fiction",
    "Kids": "Animation",
    "Soap": None,
    "Talk": None,
    "Sport": None,
}

# Table inverse : français → liste de variantes anglaises
_GENRE_VARIANTS: dict[str, list[str]] = {}
for _en, _fr in _GENRE_NORMALIZE.items():
    if _fr is not None:
        _GENRE_VARIANTS.setdefault(_fr, []).append(_en)

router = APIRouter()

# Cache mémoire des facettes de la bibliothèque, invalidé automatiquement
# dès que le nombre ou la date de mise à jour des films/séries change.
_FACETS_CACHE: dict[int, tuple[tuple[Any, ...], dict[str, list]]] = {}


def _facets_signature(session) -> tuple[Any, ...]:
    """Signature légère (2 agrégats) détectant toute mutation films/séries."""
    m_sig = session.exec(
        select(
            func.count(MovieModel.id),
            func.max(MovieModel.id),
            func.max(MovieModel.updated_at),
        )
    ).one()
    s_sig = session.exec(
        select(
            func.count(SeriesModel.id),
            func.max(SeriesModel.id),
            func.max(SeriesModel.updated_at),
        )
    ).one()
    return (m_sig, s_sig)


def _get_library_facets(session) -> dict[str, list]:
    """Calcule (ou sert du cache) les valeurs distinctes pour les filtres /library."""
    bind_key = id(session.get_bind())
    sig = _facets_signature(session)
    cached = _FACETS_CACHE.get(bind_key)
    if cached is not None and cached[0] == sig:
        return cached[1]

    # Genres distincts (normalisés EN→FR)
    raw_genres: set[str] = set()
    for gj in session.exec(
        select(MovieModel.genres_json).where(MovieModel.genres_json.is_not(None))
    ).all():
        raw_genres.update(_parse_genres(gj))
    for gj in session.exec(
        select(SeriesModel.genres_json).where(SeriesModel.genres_json.is_not(None))
    ).all():
        raw_genres.update(_parse_genres(gj))

    all_genres: set[str] = set()
    for g in raw_genres:
        if g in _GENRE_NORMALIZE:
            normalized = _GENRE_NORMALIZE[g]
            if normalized is not None:
                all_genres.add(normalized)
        else:
            all_genres.add(g)

    # Années distinctes
    movie_years = session.exec(
        select(MovieModel.year).where(MovieModel.year.is_not(None)).distinct()
    ).all()
    series_years = session.exec(
        select(SeriesModel.year).where(SeriesModel.year.is_not(None)).distinct()
    ).all()
    all_years = sorted(set(movie_years + series_years), reverse=True)

    # Valeurs techniques (films)
    raw_resolutions = session.exec(
        select(MovieModel.resolution)
        .where(MovieModel.resolution.is_not(None))
        .distinct()
    ).all()
    res_labels = {label for r in raw_resolutions if (label := _resolution_label(r))}
    all_resolutions = sorted(
        res_labels,
        key=lambda x: {"4K": 0, "1080p": 1, "720p": 2, "SD": 3}.get(x, 4),
    )

    all_codecs_video = sorted(
        r
        for r in session.exec(
            select(MovieModel.codec_video)
            .where(MovieModel.codec_video.is_not(None))
            .distinct()
        ).all()
        if r
    )
    all_codecs_audio = sorted(
        r
        for r in session.exec(
            select(MovieModel.codec_audio)
            .where(MovieModel.codec_audio.is_not(None))
            .distinct()
        ).all()
        if r
    )

    raw_langs: set[str] = set()
    for lj in session.exec(
        select(MovieModel.languages_json).where(MovieModel.languages_json.is_not(None))
    ).all():
        try:
            raw_langs.update(_json.loads(lj))
        except (ValueError, TypeError):
            pass

    facets = {
        "genres": sorted(all_genres),
        "years": all_years,
        "resolutions": all_resolutions,
        "codecs_video": all_codecs_video,
        "codecs_audio": all_codecs_audio,
        "languages": sorted(raw_langs),
    }
    # Garder le cache borné (utile pour les suites de tests créant de nombreux engines)
    if len(_FACETS_CACHE) > 32:
        _FACETS_CACHE.clear()
    _FACETS_CACHE[bind_key] = (sig, facets)
    return facets


def _matches_decade(year_val: int | None, decade: str | None) -> bool:
    """Vérifie si une année appartient à la décennie demandée (ex. '1990', 'classic')."""
    if not decade:
        return True
    if year_val is None:
        return False
    if decade == "classic":
        return year_val < 1980
    try:
        start = int(decade)
    except ValueError:
        return True
    return start <= year_val <= start + 9


@router.get("/quick-search")
async def quick_search(
    request: Request,
    q: str = "",
    type: str = "all",
    min_rating: Optional[str] = None,
    decade: Optional[str] = None,
    max_duration: Optional[str] = None,
    unwatched: Optional[str] = None,
    watchlist: Optional[str] = None,
):
    """Recherche rapide et multi-critères (films, séries, personnes) pour l'overlay."""
    from urllib.parse import urlencode

    term = (q or "").strip()
    decade_clean = (decade or "").strip() or None
    min_rating_float: float | None = None
    if min_rating:
        try:
            min_rating_float = float(min_rating)
        except (ValueError, TypeError):
            pass
    max_duration_int: int | None = None
    if max_duration:
        try:
            max_duration_int = int(max_duration)
        except (ValueError, TypeError):
            pass

    has_filters = any(
        [
            type in ("movie", "series"),
            decade_clean is not None,
            min_rating_float is not None,
            max_duration_int is not None,
            unwatched == "1",
            watchlist == "1",
        ]
    )

    if len(term) < 2 and not has_filters:
        return templates.TemplateResponse(
            request,
            "library/_quick_search_results.html",
            {
                "q": term,
                "has_query": False,
                "movies": [],
                "series": [],
                "people": [],
                "all_results_url": "/library/",
            },
        )

    viewer = get_current_viewer(request)
    norm_q = normalize_accents(term).lower() if term else ""
    movies_res: list[dict] = []
    series_res: list[dict] = []
    people_seen: dict[str, str] = {}

    with session_scope() as session:
        watched_movies = (
            viewer_state.get_watched_ids(session, viewer, "movie")
            if unwatched == "1"
            else set()
        )
        watched_series = (
            viewer_state.get_watched_ids(session, viewer, "series")
            if unwatched == "1"
            else set()
        )
        wl_movies = (
            viewer_state.get_watchlist_ids(session, viewer, "movie")
            if watchlist == "1"
            else set()
        )
        wl_series = (
            viewer_state.get_watchlist_ids(session, viewer, "series")
            if watchlist == "1"
            else set()
        )

        if type in ("all", "movie"):
            m_stmt = select(MovieModel)
            if len(term) >= 2:
                m_stmt = m_stmt.where(
                    _title_search_filter(
                        MovieModel, term, extended=False, include_akas=False
                    )
                )
            matched_movies = list(session.exec(m_stmt).all())
            if unwatched == "1":
                matched_movies = [
                    m for m in matched_movies if m.id not in watched_movies
                ]
            if watchlist == "1":
                matched_movies = [m for m in matched_movies if m.id in wl_movies]
            if decade_clean:
                matched_movies = [
                    m for m in matched_movies if _matches_decade(m.year, decade_clean)
                ]
            if min_rating_float is not None:
                matched_movies = [
                    m
                    for m in matched_movies
                    if (_best_rating(m.vote_average, m.imdb_rating) or 0.0)
                    >= min_rating_float
                ]
            if max_duration_int is not None:
                max_sec = max_duration_int * 60
                matched_movies = [
                    m
                    for m in matched_movies
                    if m.duration_seconds is not None and m.duration_seconds <= max_sec
                ]

            matched_movies.sort(
                key=lambda m: (
                    0
                    if norm_q and normalize_accents(m.title).lower().startswith(norm_q)
                    else 1,
                    -(_best_rating(m.vote_average, m.imdb_rating) or 0.0),
                    -(m.year or 0),
                )
            )
            for m in matched_movies[:8]:
                movies_res.append(
                    {
                        "id": m.id,
                        "title": m.title,
                        "year": m.year,
                        "rating": _best_rating(m.vote_average, m.imdb_rating),
                        "poster_url": _effective_poster_url(
                            m.poster_override, m.poster_path
                        ),
                        "href": f"/library/movies/{m.id}",
                    }
                )

        if type in ("all", "series") and max_duration_int is None:
            s_stmt = select(SeriesModel)
            if len(term) >= 2:
                s_stmt = s_stmt.where(
                    _title_search_filter(
                        SeriesModel, term, extended=False, include_akas=False
                    )
                )
            matched_series = list(session.exec(s_stmt).all())
            if unwatched == "1":
                matched_series = [
                    s for s in matched_series if s.id not in watched_series
                ]
            if watchlist == "1":
                matched_series = [s for s in matched_series if s.id in wl_series]
            if decade_clean:
                matched_series = [
                    s for s in matched_series if _matches_decade(s.year, decade_clean)
                ]
            if min_rating_float is not None:
                matched_series = [
                    s
                    for s in matched_series
                    if (_best_rating(s.vote_average, s.imdb_rating) or 0.0)
                    >= min_rating_float
                ]

            matched_series.sort(
                key=lambda s: (
                    0
                    if norm_q and normalize_accents(s.title).lower().startswith(norm_q)
                    else 1,
                    -(_best_rating(s.vote_average, s.imdb_rating) or 0.0),
                    -(s.year or 0),
                )
            )
            for s in matched_series[:5]:
                series_res.append(
                    {
                        "id": s.id,
                        "title": s.title,
                        "year": s.year,
                        "rating": _best_rating(s.vote_average, s.imdb_rating),
                        "poster_url": _effective_poster_url(
                            s.poster_override, s.poster_path
                        ),
                        "href": f"/library/series/{s.id}",
                    }
                )

        # Personnes (réalisateurs et acteurs) uniquement quand un texte est saisi
        if len(term) >= 2:
            for director_raw in session.exec(
                select(MovieModel.director)
                .where(MovieModel.director.is_not(None))
                .distinct()
            ).all():
                if not director_raw:
                    continue
                for name in director_raw.split(","):
                    clean = name.strip()
                    if clean and norm_q in normalize_accents(clean).lower():
                        people_seen.setdefault(clean, "Réalisateur")
                        if len(people_seen) >= 4:
                            break
                if len(people_seen) >= 4:
                    break

            if len(people_seen) < 4:
                for director_raw in session.exec(
                    select(SeriesModel.director)
                    .where(SeriesModel.director.is_not(None))
                    .distinct()
                ).all():
                    if not director_raw:
                        continue
                    for name in director_raw.split(","):
                        clean = name.strip()
                        if clean and norm_q in normalize_accents(clean).lower():
                            people_seen.setdefault(clean, "Créateur")
                            if len(people_seen) >= 4:
                                break
                    if len(people_seen) >= 4:
                        break

            if len(people_seen) < 4:
                for cast_raw in session.exec(
                    select(MovieModel.cast_json).where(
                        MovieModel.cast_json.is_not(None)
                    )
                ).all():
                    for actor in _parse_genres(cast_raw):
                        if actor and norm_q in normalize_accents(actor).lower():
                            people_seen.setdefault(actor, "Acteur")
                            if len(people_seen) >= 4:
                                break
                    if len(people_seen) >= 4:
                        break

    qs_params: dict[str, str] = {}
    if term:
        qs_params["q"] = term
    if type in ("movie", "series"):
        qs_params["type"] = type
    if min_rating_float is not None:
        qs_params["min_rating"] = (min_rating or "").strip()
    if decade_clean:
        qs_params["decade"] = decade_clean
    if max_duration_int is not None:
        qs_params["max_duration"] = str(max_duration_int)
    if unwatched == "1":
        qs_params["unwatched"] = "1"
    if watchlist == "1":
        qs_params["watchlist"] = "1"
    all_results_url = f"/library/?{urlencode(qs_params)}" if qs_params else "/library/"

    people_res = [{"name": n, "role": r} for n, r in list(people_seen.items())[:4]]
    return templates.TemplateResponse(
        request,
        "library/_quick_search_results.html",
        {
            "q": term,
            "has_query": True,
            "movies": movies_res,
            "series": series_res,
            "people": people_res,
            "all_results_url": all_results_url,
        },
    )


@router.get("/")
async def library_index(
    request: Request,
    type: str = "all",
    genre: Optional[str] = None,
    year: Optional[str] = None,
    decade: Optional[str] = None,
    min_rating: Optional[str] = None,
    max_duration: Optional[str] = None,
    q: Optional[str] = None,
    person: Optional[str] = None,
    person_role: Optional[str] = None,
    resolution: Optional[str] = None,
    codec_video: Optional[str] = None,
    codec_audio: Optional[str] = None,
    language: Optional[str] = None,
    no_file: Optional[str] = None,
    no_poster: Optional[str] = None,
    incomplete_series: Optional[str] = None,
    missing_episodes: Optional[str] = None,
    missing_seasons: Optional[str] = None,
    search_mode: str = "title",
    unwatched: Optional[str] = None,
    watchlist: Optional[str] = None,
    sort: str = "title",
    order: str = "desc",
    page: int = 1,
):
    """Page principale de la bibliotheque avec filtres et pagination."""
    viewer = get_current_viewer(request)
    # Convertir year, min_rating et max_duration (le formulaire envoie "" quand vide)
    year_int: int | None = None
    if year:
        try:
            year_int = int(year)
        except (ValueError, TypeError):
            pass

    min_rating_float: float | None = None
    if min_rating:
        try:
            min_rating_float = float(min_rating)
        except (ValueError, TypeError):
            pass

    max_duration_int: int | None = None
    if max_duration:
        try:
            max_duration_int = int(max_duration)
        except (ValueError, TypeError):
            pass

    decade_clean = (decade or "").strip() or None

    # Des espaces seuls ne sont pas une recherche
    q = (q or "").strip()

    with session_scope() as session:
        # Filtres propres aux séries : dès qu'un est actif, aucun film ne doit
        # apparaître (sinon « Tous » les laisse passer).
        series_only_filter = (
            incomplete_series == "1"
            or missing_episodes == "1"
            or missing_seasons == "1"
        )
        items = []

        # Recherche par titre alternatif (akas IMDb) si la table est présente
        akas_available = bool(q) and _akas_table_exists(session)

        # États personnels du spectateur actif (Vu & liste « À voir »)
        watched_movie_ids = viewer_state.get_watched_ids(session, viewer, "movie")
        watched_series_ids = viewer_state.get_watched_ids(session, viewer, "series")
        watchlist_movie_ids = viewer_state.get_watchlist_ids(session, viewer, "movie")
        watchlist_series_ids = viewer_state.get_watchlist_ids(session, viewer, "series")

        # --- Films ---
        # « Séries incomplètes » est un filtre propre aux séries : quand il est
        # actif, aucun film ne doit apparaître (sinon « Tous » les laisse passer).
        if type in ("all", "movie") and not series_only_filter:
            movie_stmt = select(MovieModel)
            if q:
                movie_stmt = movie_stmt.where(
                    _title_search_filter(
                        MovieModel,
                        q,
                        extended=(search_mode == "extended"),
                        include_akas=akas_available,
                    )
                )
            if year_int:
                movie_stmt = movie_stmt.where(MovieModel.year == year_int)
            if genre:
                from sqlalchemy import or_ as sa_or

                genre_conditions = [
                    MovieModel.genres_json.contains(_genre_json_escaped(genre))
                ]
                for variant in _GENRE_VARIANTS.get(genre, []):
                    genre_conditions.append(
                        MovieModel.genres_json.contains(_genre_json_escaped(variant))
                    )
                movie_stmt = movie_stmt.where(sa_or(*genre_conditions))
            if person:
                if person_role == "director":
                    movie_stmt = movie_stmt.where(
                        MovieModel.director.contains(person, autoescape=True)
                    )
                elif person_role == "actor":
                    movie_stmt = movie_stmt.where(
                        MovieModel.cast_json.contains(
                            _genre_json_escaped(person), autoescape=True
                        )
                    )
                else:
                    movie_stmt = movie_stmt.where(
                        MovieModel.director.contains(person, autoescape=True)
                        | MovieModel.cast_json.contains(
                            _genre_json_escaped(person), autoescape=True
                        )
                    )
            if codec_video:
                movie_stmt = movie_stmt.where(MovieModel.codec_video == codec_video)
            if codec_audio:
                movie_stmt = movie_stmt.where(MovieModel.codec_audio == codec_audio)
            if language:
                movie_stmt = movie_stmt.where(
                    MovieModel.languages_json.contains(f'"{language}"')
                )
            if no_file == "1":
                movie_stmt = movie_stmt.where(MovieModel.file_path.is_(None))
            if no_poster == "1":
                movie_stmt = movie_stmt.where(MovieModel.poster_path.is_(None))

            movies = session.exec(movie_stmt).all()

            if unwatched == "1":
                movies = [m for m in movies if m.id not in watched_movie_ids]
            if watchlist == "1":
                movies = [m for m in movies if m.id in watchlist_movie_ids]
            if decade_clean:
                movies = [m for m in movies if _matches_decade(m.year, decade_clean)]
            if min_rating_float is not None:
                movies = [
                    m
                    for m in movies
                    if (_best_rating(m.vote_average, m.imdb_rating) or 0.0)
                    >= min_rating_float
                ]
            if max_duration_int is not None:
                max_sec = max_duration_int * 60
                movies = [
                    m
                    for m in movies
                    if m.duration_seconds is not None and m.duration_seconds <= max_sec
                ]

            # Filtre resolution cote Python (label converti)
            if resolution:
                movies = [
                    m for m in movies if _resolution_label(m.resolution) == resolution
                ]

            version_counts = count_versions_by_movie(session)
            for m in movies:
                rating = _best_rating(m.vote_average, m.imdb_rating)
                # Label langue compact pour badge grille
                langs = _parse_genres(m.languages_json)  # réutilise le parser JSON
                if len(langs) > 1:
                    lang_label = "Multi"
                elif langs:
                    lang_label = langs[0].upper()
                else:
                    lang_label = ""
                items.append(
                    {
                        "id": m.id,
                        "type": "movie",
                        "title": m.title,
                        "imdb_id": m.imdb_id,
                        "original_title": m.original_title,
                        "year": m.year,
                        "genres": _parse_genres(m.genres_json),
                        "poster_url": _effective_poster_url(
                            m.poster_override, m.poster_path
                        ),
                        "rating": rating,
                        "rating_source": "IMDb"
                        if m.imdb_rating is not None
                        else "TMDB",
                        "resolution": m.resolution,
                        "resolution_label": _resolution_label(m.resolution),
                        "codec_video": m.codec_video,
                        "codec_audio": m.codec_audio,
                        "language_label": lang_label,
                        "watched": m.id in watched_movie_ids,
                        "in_watchlist": m.id in watchlist_movie_ids,
                        "created_at": m.created_at,
                        "collection_name": m.collection_name,
                        "collection_id": m.collection_id,
                        "version_count": version_counts.get(m.id, 1),
                    }
                )

        # --- Series ---
        # Les filtres techniques (resolution, codec, langue) ne s'appliquent pas aux series
        if (
            type in ("all", "series")
            and not resolution
            and not codec_video
            and not codec_audio
            and not language
            and not no_file
            and max_duration_int is None
        ):
            series_stmt = select(SeriesModel)
            if q:
                series_stmt = series_stmt.where(
                    _title_search_filter(
                        SeriesModel,
                        q,
                        extended=(search_mode == "extended"),
                        include_akas=akas_available,
                    )
                )
            if year_int:
                series_stmt = series_stmt.where(SeriesModel.year == year_int)
            if genre:
                from sqlalchemy import or_ as sa_or

                genre_conditions_s = [
                    SeriesModel.genres_json.contains(_genre_json_escaped(genre))
                ]
                for variant in _GENRE_VARIANTS.get(genre, []):
                    genre_conditions_s.append(
                        SeriesModel.genres_json.contains(_genre_json_escaped(variant))
                    )
                series_stmt = series_stmt.where(sa_or(*genre_conditions_s))
            if person:
                if person_role == "director":
                    series_stmt = series_stmt.where(
                        SeriesModel.director.contains(person, autoescape=True)
                    )
                elif person_role == "actor":
                    series_stmt = series_stmt.where(
                        SeriesModel.cast_json.contains(
                            _genre_json_escaped(person), autoescape=True
                        )
                    )
                else:
                    series_stmt = series_stmt.where(
                        SeriesModel.director.contains(person, autoescape=True)
                        | SeriesModel.cast_json.contains(
                            _genre_json_escaped(person), autoescape=True
                        )
                    )

            if no_poster == "1":
                series_stmt = series_stmt.where(SeriesModel.poster_path.is_(None))
            if incomplete_series == "1":
                series_stmt = series_stmt.where(
                    SeriesModel.completeness_status == "incomplete"
                )
            if missing_episodes == "1" or missing_seasons == "1":
                from sqlalchemy import or_ as sa_or

                granular_conditions = []
                if missing_episodes == "1":
                    granular_conditions.append(
                        SeriesModel.has_missing_episodes == True  # noqa: E712
                    )
                if missing_seasons == "1":
                    granular_conditions.append(
                        SeriesModel.has_missing_seasons == True  # noqa: E712
                    )
                series_stmt = series_stmt.where(sa_or(*granular_conditions))

            all_series = session.exec(series_stmt).all()
            if unwatched == "1":
                all_series = [s for s in all_series if s.id not in watched_series_ids]
            if watchlist == "1":
                all_series = [s for s in all_series if s.id in watchlist_series_ids]
            if decade_clean:
                all_series = [
                    s for s in all_series if _matches_decade(s.year, decade_clean)
                ]
            if min_rating_float is not None:
                all_series = [
                    s
                    for s in all_series
                    if (_best_rating(s.vote_average, s.imdb_rating) or 0.0)
                    >= min_rating_float
                ]

            for s in all_series:
                rating = _best_rating(s.vote_average, s.imdb_rating)
                items.append(
                    {
                        "id": s.id,
                        "type": "series",
                        "title": s.title,
                        "imdb_id": s.imdb_id,
                        "original_title": s.original_title,
                        "year": s.year,
                        "genres": _parse_genres(s.genres_json),
                        "poster_url": _effective_poster_url(
                            s.poster_override, s.poster_path
                        ),
                        "rating": rating,
                        "rating_source": "IMDb"
                        if s.imdb_rating is not None
                        else "TMDB",
                        "resolution": None,
                        "resolution_label": "",
                        "codec_video": None,
                        "codec_audio": None,
                        "watched": s.id in watched_series_ids,
                        "in_watchlist": s.id in watchlist_series_ids,
                        "created_at": s.created_at,
                        "completeness_status": s.completeness_status,
                    }
                )

        # --- Tri ---
        descending = order == "desc"
        if sort == "year":
            items.sort(
                key=lambda x: (x["year"] or 0, title_sort_key(x["title"])),
                reverse=descending,
            )
        elif sort == "rating":
            items.sort(
                key=lambda x: (x["rating"] or 0, title_sort_key(x["title"])),
                reverse=descending,
            )
        elif sort == "resolution":
            items.sort(
                key=lambda x: (
                    _resolution_pixels(x.get("resolution")),
                    title_sort_key(x["title"]),
                ),
                reverse=descending,
            )
        elif sort == "codec_video":
            items.sort(
                key=lambda x: (
                    x.get("codec_video") or "",
                    title_sort_key(x["title"]),
                ),
                reverse=descending,
            )
        elif sort == "codec_audio":
            items.sort(
                key=lambda x: (
                    x.get("codec_audio") or "",
                    title_sort_key(x["title"]),
                ),
                reverse=descending,
            )
        elif sort == "created_at":
            items.sort(
                key=lambda x: (
                    x.get("created_at") or datetime.min,
                    title_sort_key(x["title"]),
                ),
                reverse=descending,
            )
        else:  # title
            items.sort(key=lambda x: title_sort_key(x["title"]), reverse=descending)

        # --- Pagination ---
        total_items = len(items)
        total_pages = max(1, math.ceil(total_items / ITEMS_PER_PAGE))
        page = max(1, min(page, total_pages))
        start = (page - 1) * ITEMS_PER_PAGE
        page_items = items[start : start + ITEMS_PER_PAGE]

        # Si un résultat n'apparaît que via un titre alternatif (akas IMDb FR
        # ou anglais) ou via son titre original, afficher ce titre pour
        # expliquer sa présence. L'alias français est préféré.
        if q:
            norm_q = normalize_accents(q).lower().replace("-", " ")

            def _norm(t: str) -> str:
                return normalize_accents(t).lower().replace("-", " ")

            need = [it for it in page_items if norm_q not in _norm(it["title"])]
            aliases = {}
            if akas_available:
                tconsts = [it["imdb_id"] for it in need if it.get("imdb_id")]
                if tconsts:
                    aliases = _matched_french_aliases(session, tconsts, q)
            for it in need:
                alias = aliases.get(it.get("imdb_id"))
                original = it.get("original_title")
                if not alias and original and norm_q in _norm(original):
                    alias = original
                if alias:
                    it["matched_alias"] = alias

        facets = _get_library_facets(session)

    context = {
        "items": page_items,
        "total_items": total_items,
        "page": page,
        "total_pages": total_pages,
        "genres": facets["genres"],
        "years": facets["years"],
        "resolutions": facets["resolutions"],
        "codecs_video": facets["codecs_video"],
        "codecs_audio": facets["codecs_audio"],
        "languages": facets["languages"],
        "current_type": type,
        "current_genre": genre,
        "current_year": year_int,
        "current_decade": decade_clean or "",
        "current_min_rating": (min_rating or "").strip(),
        "current_max_duration": (max_duration or "").strip(),
        "current_q": q or "",
        "current_person": person or "",
        "current_person_role": person_role or "",
        "current_resolution": resolution or "",
        "current_codec_video": codec_video or "",
        "current_codec_audio": codec_audio or "",
        "current_language": language or "",
        "current_no_file": no_file == "1",
        "current_no_poster": no_poster == "1",
        "current_missing_episodes": missing_episodes == "1",
        "current_missing_seasons": missing_seasons == "1",
        "current_search_mode": search_mode,
        "current_unwatched": unwatched == "1",
        "current_watchlist": watchlist == "1",
        "current_sort": sort,
        "current_order": order,
    }

    # Vérifier si l'utilisateur est sur la machine maître (pour bouton suppression)
    context["is_local"] = is_master_request(request)

    # Si requete HTMX, retourner filtres + grille (le bloc #library-content)
    if request.headers.get("HX-Request"):
        response = templates.TemplateResponse(request, "library/_content.html", context)
        response.headers["Vary"] = "HX-Request"
        response.headers["Cache-Control"] = "no-store"
        return response

    response = templates.TemplateResponse(request, "library/index.html", context)
    response.headers["Vary"] = "HX-Request"
    # Jamais resservie depuis le cache : après une fusion ou une suppression,
    # le retour arrière réaffichait des fiches qui n'existent plus.
    response.headers["Cache-Control"] = "no-store"
    return response
