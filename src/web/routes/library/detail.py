"""
Routes de détail — fiches film et série.
"""

import json

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse
from sqlmodel import select

from ....infrastructure.persistence.database import get_session, session_scope
from ....infrastructure.persistence.models import (
    EpisodeModel,
    MovieModel,
    MoviePartModel,
    MovieVersionModel,
    SeriesModel,
    VideoFileModel,
)
from ....services import viewer_state
from ....services.recommendations import get_similar_movies, get_similar_series
from ....services.completeness.missing_export import (
    build_missing_entries,
    format_entries,
)
from ....services.completeness.quality_profile import (
    build_quality_targets,
    format_profile,
)
from ....services.completeness.recompute import recompute_completeness_for_series
from ...deps import templates
from ...viewer import get_current_viewer
from .helpers import (
    _find_movie_file,
    _format_duration,
    _get_storage_genre_info,
    _parse_genres,
    _poster_url,
    _resolution_label,
)

router = APIRouter()


@router.get("/movies/{movie_id}")
async def movie_detail(request: Request, movie_id: int):
    """Page de detail d'un film."""
    viewer = get_current_viewer(request)
    with session_scope(get_session) as session:
        movie = session.get(MovieModel, movie_id)
        if not movie:
            return templates.TemplateResponse(
                request,
                "library/not_found.html",
                {"entity_type": "film", "entity_id": movie_id},
                status_code=404,
            )

        genres = _parse_genres(movie.genres_json)
        poster_url = _poster_url(movie.poster_path)
        duration = _format_duration(movie.duration_seconds)

        # État personnel du spectateur actif (Vu, note, À voir, reprise)
        vstate = viewer_state.get_state(session, viewer, "movie", movie_id)

        # Chercher le VideoFile associe pour les infos symlink/technique
        video_file = None
        if movie.file_path:
            video_file = session.exec(
                select(VideoFileModel).where(VideoFileModel.path == movie.file_path)
            ).first()

        # Charger les parties supplementaires (>= Partie 2)
        parts = session.exec(
            select(MoviePartModel)
            .where(MoviePartModel.movie_id == movie_id)
            .order_by(MoviePartModel.part_number)
        ).all()

        # Versions supplementaires (la version par defaut reste sur la fiche)
        extra_versions = session.exec(
            select(MovieVersionModel)
            .where(MovieVersionModel.movie_id == movie_id)
            .order_by(MovieVersionModel.id)
        ).all()

        similar_items = get_similar_movies(session, movie, limit=6)

    # Si pas de file_path en DB, chercher dans video/Films/ par titre
    file_info = None
    if not movie.file_path and not video_file:
        file_info = _find_movie_file(movie.title, movie.year, movie.original_title)
        # Si un VideoFile a ete trouve, l'utiliser pour les infos techniques
        if file_info and file_info.get("video_file"):
            video_file = file_info.pop("video_file")

    # Metadonnees techniques pour les cartouches
    resolution_label = _resolution_label(movie.resolution)
    languages = movie.languages if hasattr(movie, "languages") else []

    # Genre de rangement (prioritaire selon hiérarchie + dossier réel)
    storage_genre, storage_folder = _get_storage_genre_info(genres)

    # Fiche fantôme : ni file_path en base, ni fichier retrouvé sur disque.
    is_phantom = not movie.file_path and video_file is None and file_info is None

    # Partage Jellyfin : ce film est-il le partage actif ?
    share_is_active = False
    if hasattr(request.app.state, "container"):
        share_svc = request.app.state.container.share_service()
        try:
            active_share = share_svc.get_active_share()
        finally:
            if hasattr(share_svc, "close"):
                share_svc.close()
        share_is_active = bool(
            active_share
            and active_share.media_type == "movie"
            and active_share.media_id == movie.id
        )

    return templates.TemplateResponse(
        request,
        "library/movie_detail.html",
        {
            "movie": movie,
            "movie_id": movie.id,
            "parts": parts,
            "versions": _build_versions(movie, extra_versions),
            "watched": vstate.watched,
            "personal_rating": vstate.personal_rating,
            "in_watchlist": vstate.in_watchlist,
            "resume_seconds": vstate.position_seconds,
            "resume_duration": vstate.duration_seconds or movie.duration_seconds,
            "genres": genres,
            "poster_url": poster_url,
            "duration": duration,
            "video_file": video_file,
            "file_info": file_info,
            "resolution_label": resolution_label,
            "languages": languages,
            "storage_genre": storage_genre,
            "storage_folder": storage_folder,
            "is_phantom": is_phantom,
            "share_is_active": share_is_active,
            "similar_items": similar_items,
        },
    )


def _version_row(source, *, entity_type: str, entity_id: int, default: bool) -> dict:
    """Ligne du bloc « Versions » : libellé technique d'un fichier."""
    from ....services.duplicate_detector import _format_size

    path = source.file_path or source.symlink_path or ""
    details = [
        _resolution_label(source.resolution),
        source.codec_video,
        source.codec_audio,
        _format_size(source.file_size_bytes) if source.file_size_bytes else None,
    ]
    return {
        "entity_type": entity_type,
        "entity_id": entity_id,
        "label": " · ".join(d for d in details if d),
        "filename": path.split("/")[-1],
        "is_default": default,
    }


def _build_versions(movie, extra_versions) -> list[dict]:
    """Versions affichées sur la fiche : la version par défaut puis les autres.

    Vide si le film n'a qu'une version (pas de bloc affiché).
    """
    if not extra_versions:
        return []
    rows = [_version_row(movie, entity_type="movies", entity_id=movie.id, default=True)]
    rows += [
        _version_row(v, entity_type="movie-versions", entity_id=v.id, default=False)
        for v in extra_versions
    ]
    return rows


@router.post("/movies/{movie_id}/toggle-watched")
async def toggle_watched(request: Request, movie_id: int):
    """Toggle l'etat watched d'un film pour le spectateur actif."""
    viewer = get_current_viewer(request)
    with session_scope(get_session) as session:
        movie = session.get(MovieModel, movie_id)
        if not movie:
            return HTMLResponse("Film non trouvé", status_code=404)
        state = viewer_state.toggle_watched(session, viewer, "movie", movie_id)
        watched = state.watched
    return templates.TemplateResponse(
        request,
        "library/_watched_btn.html",
        {"movie_id": movie_id, "watched": watched},
    )


@router.post("/movies/{movie_id}/toggle-watchlist")
async def toggle_movie_watchlist(request: Request, movie_id: int):
    """Ajoute ou retire un film de la liste « À voir » du spectateur actif."""
    viewer = get_current_viewer(request)
    with session_scope(get_session) as session:
        movie = session.get(MovieModel, movie_id)
        if not movie:
            return HTMLResponse("Film non trouvé", status_code=404)
        state = viewer_state.toggle_watchlist(session, viewer, "movie", movie_id)
        in_watchlist = state.in_watchlist
    return templates.TemplateResponse(
        request,
        "library/_watchlist_btn.html",
        {"entity_path": "movies", "entity_id": movie_id, "in_watchlist": in_watchlist},
    )


@router.post("/movies/{movie_id}/rate")
async def rate_movie(request: Request, movie_id: int, rating: int = Form(...)):
    """Met a jour la note personnelle d'un film pour le spectateur actif."""
    viewer = get_current_viewer(request)
    clamped = max(1, min(5, rating))
    with session_scope(get_session) as session:
        movie = session.get(MovieModel, movie_id)
        if not movie:
            return HTMLResponse("Film non trouvé", status_code=404)
        state = viewer_state.set_rating(session, viewer, "movie", movie_id, clamped)
        current_rating = state.personal_rating
    return templates.TemplateResponse(
        request,
        "library/_star_rating.html",
        {"movie_id": movie_id, "personal_rating": current_rating},
    )


def _quality_targets(episodes, detail: dict | None) -> list[dict]:
    """Formate pour l'affichage les qualités à rechercher."""
    return [
        {
            "scope": profile.scope_label,
            "label": format_profile(profile),
            "sample_size": profile.sample_size,
            "mixed": profile.mixed,
        }
        for profile in build_quality_targets(episodes, detail)
    ]


def _missing_export_text(session, series_id: int) -> str:
    """Liste des manques d'une série, prête à copier depuis le cartouche."""
    return format_entries(
        build_missing_entries(session, series_ids=[series_id]), "text"
    )


def _parse_completeness_detail(series: SeriesModel) -> dict | None:
    """Décode le détail de complétude persisté (None si absent ou illisible)."""
    if not series.completeness_missing_json:
        return None
    try:
        return json.loads(series.completeness_missing_json)
    except (ValueError, TypeError):
        return None


@router.get("/series/{series_id}")
async def series_detail(request: Request, series_id: int):
    """Page de detail d'une serie avec episodes groupes par saison."""
    viewer = get_current_viewer(request)
    with session_scope(get_session) as session:
        series = session.get(SeriesModel, series_id)
        if not series:
            return templates.TemplateResponse(
                request,
                "library/not_found.html",
                {"entity_type": "série", "entity_id": series_id},
                status_code=404,
            )

        genres = _parse_genres(series.genres_json)
        poster_url = _poster_url(series.poster_path)

        # État personnel du spectateur actif sur la série
        vstate = viewer_state.get_state(session, viewer, "series", series_id)

        # Charger les episodes groupes par saison
        episodes = list(
            session.exec(
                select(EpisodeModel)
                .where(EpisodeModel.series_id == series_id)
                .order_by(EpisodeModel.season_number, EpisodeModel.episode_number)
            ).all()
        )

        # Progression par épisode pour le spectateur actif
        series_progress = viewer_state.get_series_progress(
            session, viewer, series_id, episodes
        )

        # Grouper par saison
        seasons: dict[int, list] = {}
        for ep in episodes:
            if ep.season_number not in seasons:
                seasons[ep.season_number] = []
            seasons[ep.season_number].append(ep)

        season_all_watched: dict[int, bool] = {}
        for s_num, s_eps in seasons.items():
            season_all_watched[s_num] = bool(s_eps) and all(
                ep.id in series_progress.episode_states
                and series_progress.episode_states[ep.id].watched
                for ep in s_eps
            )

        total_episodes = len(episodes)

        # Fiche fantôme : aucun épisode ne porte de fichier réel. Permet
        # d'offrir la suppression d'un doublon laissé par un mauvais matching.
        is_phantom = not any(ep.file_path for ep in episodes)

        # Agreger les metadonnees techniques des episodes
        ep_resolutions: set[str] = set()
        ep_codecs_video: set[str] = set()
        ep_codecs_audio: set[str] = set()
        ep_languages: set[str] = set()
        for ep in episodes:
            if ep.resolution:
                ep_resolutions.add(_resolution_label(ep.resolution))
            if ep.codec_video:
                ep_codecs_video.add(ep.codec_video)
            if ep.codec_audio:
                ep_codecs_audio.add(ep.codec_audio)
            for lang in ep.languages:
                ep_languages.add(lang)

        # Détail de complétude (phase série-completeness) pour la fiche série,
        # et qualités à rechercher qui en découlent (session encore ouverte).
        completeness_detail = _parse_completeness_detail(series)
        quality_targets = _quality_targets(episodes, completeness_detail)
        missing_export_text = _missing_export_text(session, series_id)
        similar_items = get_similar_series(session, series, limit=6)

    # Partage Jellyfin : cette série est-elle le partage actif ?
    share_is_active = False
    if hasattr(request.app.state, "container"):
        share_svc = request.app.state.container.share_service()
        try:
            active_share = share_svc.get_active_share()
        finally:
            if hasattr(share_svc, "close"):
                share_svc.close()
        share_is_active = bool(
            active_share
            and active_share.media_type == "series"
            and active_share.media_id == series.id
        )

    return templates.TemplateResponse(
        request,
        "library/series_detail.html",
        {
            "series": series,
            "series_id": series.id,
            "completeness_status": series.completeness_status,
            "completeness_detail": completeness_detail,
            "quality_targets": quality_targets,
            "missing_export_text": missing_export_text,
            "watched": vstate.watched,
            "personal_rating": vstate.personal_rating,
            "in_watchlist": vstate.in_watchlist,
            "series_progress": series_progress,
            "season_all_watched": season_all_watched,
            "genres": genres,
            "poster_url": poster_url,
            "seasons": dict(sorted(seasons.items())),
            "total_episodes": total_episodes,
            "ep_resolutions": sorted(ep_resolutions),
            "ep_codecs_video": sorted(ep_codecs_video),
            "ep_codecs_audio": sorted(ep_codecs_audio),
            "ep_languages": sorted(ep_languages),
            "first_episode": episodes[0] if episodes else None,
            "is_phantom": is_phantom,
            "share_is_active": share_is_active,
            "similar_items": similar_items,
        },
    )


@router.post("/series/{series_id}/toggle-watched")
async def toggle_series_watched(request: Request, series_id: int):
    """Toggle l'etat watched d'une serie pour le spectateur actif."""
    viewer = get_current_viewer(request)
    with session_scope(get_session) as session:
        series = session.get(SeriesModel, series_id)
        if not series:
            return HTMLResponse("Série non trouvée", status_code=404)
        state = viewer_state.toggle_watched(session, viewer, "series", series_id)
        watched = state.watched
    response = templates.TemplateResponse(
        request,
        "library/_watched_btn_series.html",
        {"series_id": series_id, "watched": watched},
    )
    response.headers["HX-Refresh"] = "true"
    return response


@router.post("/series/{series_id}/toggle-watchlist")
async def toggle_series_watchlist(request: Request, series_id: int):
    """Ajoute ou retire une série de la liste « À voir » du spectateur actif."""
    viewer = get_current_viewer(request)
    with session_scope(get_session) as session:
        series = session.get(SeriesModel, series_id)
        if not series:
            return HTMLResponse("Série non trouvée", status_code=404)
        state = viewer_state.toggle_watchlist(session, viewer, "series", series_id)
        in_watchlist = state.in_watchlist
    return templates.TemplateResponse(
        request,
        "library/_watchlist_btn.html",
        {"entity_path": "series", "entity_id": series_id, "in_watchlist": in_watchlist},
    )


@router.post("/episodes/{episode_id}/toggle-watched")
async def toggle_episode_watched(request: Request, episode_id: int):
    """Bascule le statut Vu d'un épisode individuel pour le spectateur actif."""
    viewer = get_current_viewer(request)
    with session_scope(get_session) as session:
        episode = session.get(EpisodeModel, episode_id)
        if not episode:
            return HTMLResponse("Épisode non trouvé", status_code=404)
        state = viewer_state.toggle_watched(session, viewer, "episode", episode_id)
        ep_watched = state.watched
    return templates.TemplateResponse(
        request,
        "library/_episode_watched_btn.html",
        {"episode_id": episode_id, "ep_watched": ep_watched},
    )


@router.post("/series/{series_id}/seasons/{season_number}/toggle-watched")
async def toggle_season_watched_route(
    request: Request, series_id: int, season_number: int
):
    """Bascule tous les épisodes d'une saison en Vu / Non-vu pour le spectateur actif."""
    viewer = get_current_viewer(request)
    with session_scope(get_session) as session:
        series = session.get(SeriesModel, series_id)
        if not series:
            return HTMLResponse("Série non trouvée", status_code=404)
        all_watched = viewer_state.toggle_season_watched(
            session, viewer, series_id, season_number
        )
    label = "Saison vue" if all_watched else "Tout marquer vu"
    return HTMLResponse(label, headers={"HX-Refresh": "true"})


@router.post("/series/{series_id}/completeness/recheck")
async def recheck_series_completeness(request: Request, series_id: int):
    """Relance la vérification TVDB de complétude et rend le cartouche à jour.

    Le verdict persisté devient périmé dès que la série gagne des épisodes hors
    transfert (ré-association, import manuel) : ce endpoint le recalcule pour
    cette seule série, sans attendre la vérification globale de maintenance.
    """
    with session_scope(get_session) as session:
        series = session.get(SeriesModel, series_id)
        if not series:
            return HTMLResponse("Série non trouvée", status_code=404)

        tvdb_client = request.app.state.container.tvdb_client()
        recomputed = await recompute_completeness_for_series(
            session, tvdb_client, [series_id]
        )
        session.refresh(series)
        completeness_status = series.completeness_status
        completeness_detail = _parse_completeness_detail(series)
        episodes = session.exec(
            select(EpisodeModel).where(EpisodeModel.series_id == series_id)
        ).all()
        quality_targets = _quality_targets(episodes, completeness_detail)
        missing_export_text = _missing_export_text(session, series_id)

    return templates.TemplateResponse(
        request,
        "library/_completeness_block.html",
        {
            "series_id": series_id,
            "completeness_status": completeness_status,
            "completeness_detail": completeness_detail,
            "quality_targets": quality_targets,
            "missing_export_text": missing_export_text,
            "recheck_error": recomputed == 0,
            "badge_oob": True,
        },
    )


@router.post("/series/{series_id}/rate")
async def rate_series(request: Request, series_id: int, rating: int = Form(...)):
    """Met a jour la note personnelle d'une serie pour le spectateur actif."""
    viewer = get_current_viewer(request)
    clamped = max(1, min(5, rating))
    with session_scope(get_session) as session:
        series = session.get(SeriesModel, series_id)
        if not series:
            return HTMLResponse("Série non trouvée", status_code=404)
        state = viewer_state.set_rating(session, viewer, "series", series_id, clamped)
        current_rating = state.personal_rating
    return templates.TemplateResponse(
        request,
        "library/_star_rating_series.html",
        {"series_id": series_id, "personal_rating": current_rating},
    )


async def _render_trailer_modal(
    request: Request, *, title: str, tmdb_id: int | None, media_type: str
):
    trailer = None
    tmdb_client = None
    if hasattr(request.app.state, "container"):
        tmdb_client = request.app.state.container.tmdb_client()
    if tmdb_client is not None and tmdb_id:
        trailer = await tmdb_client.get_trailer(str(tmdb_id), media_type=media_type)
    return templates.TemplateResponse(
        request,
        "library/_trailer_modal.html",
        {
            "title": title,
            "trailer": trailer,
            "tmdb_available": tmdb_client is not None,
        },
    )


@router.get("/movies/{movie_id}/trailer")
async def movie_trailer(request: Request, movie_id: int):
    """Charge à la demande la bande-annonce YouTube d'un film via TMDB."""
    with session_scope(get_session) as session:
        movie = session.get(MovieModel, movie_id)
        if not movie:
            return HTMLResponse("Film non trouvé", status_code=404)
        title, tmdb_id = movie.title, movie.tmdb_id
    return await _render_trailer_modal(
        request, title=title, tmdb_id=tmdb_id, media_type="movie"
    )


@router.get("/series/{series_id}/trailer")
async def series_trailer(request: Request, series_id: int):
    """Charge à la demande la bande-annonce YouTube d'une série via TMDB."""
    with session_scope(get_session) as session:
        series = session.get(SeriesModel, series_id)
        if not series:
            return HTMLResponse("Série non trouvée", status_code=404)
        title, tmdb_id = series.title, series.tmdb_id
    return await _render_trailer_modal(
        request, title=title, tmdb_id=tmdb_id, media_type="tv"
    )
