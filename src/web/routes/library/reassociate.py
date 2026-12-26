"""
Routes de ré-association TMDB — correction manuelle des associations films et séries.
"""

import asyncio
import html
import json
import re
from datetime import date

from src.utils.helpers import utcnow
from pathlib import Path

from fastapi import APIRouter, Form, Query, Request
from fastapi.responses import HTMLResponse, Response
from sqlmodel import select

from loguru import logger

from ....adapters.parsing.guessit_parser import GuessitFilenameParser
from ....infrastructure.persistence.database import get_session
from ....infrastructure.persistence.models import (
    ConfirmedAssociationModel,
    EpisodeModel,
    MovieModel,
    MoviePartModel,
    MovieVersionModel,
    SeriesModel,
)
from ...deps import master_only, templates
from ..quality import _remove_from_cache as _remove_from_quality_cache
from ..validation import ExternalIdType, lookup_external_id
from .helpers import (
    _duration_indicator,
    _find_movie_file,
    _format_duration,
    _get_file_duration,
    _get_local_series_counts,
    _poster_url,
    _series_indicator,
)

_parser = GuessitFilenameParser()


def _populate_tech_from_filename(movie: MovieModel) -> None:
    """Peuple les métadonnées techniques manquantes depuis le nom de fichier."""
    # Essayer les deux sources : le symlink (nom standardisé) est souvent plus riche
    paths_to_try = [p for p in (movie.symlink_path, movie.file_path) if p]
    if not paths_to_try:
        return

    best_parsed = None
    best_score = -1
    for path in paths_to_try:
        parsed = _parser.parse(Path(path).name)
        score = sum(
            1
            for v in (
                parsed.video_codec,
                parsed.audio_codec,
                parsed.resolution,
                parsed.language,
            )
            if v
        )
        if score > best_score:
            best_score = score
            best_parsed = parsed

    if not best_parsed:
        return

    if not movie.codec_video and best_parsed.video_codec:
        movie.codec_video = best_parsed.video_codec
    if not movie.codec_audio and best_parsed.audio_codec:
        movie.codec_audio = best_parsed.audio_codec
    if not movie.resolution and best_parsed.resolution:
        movie.resolution = best_parsed.resolution
    if not movie.languages_json and best_parsed.language:
        langs = (
            [best_parsed.language]
            if isinstance(best_parsed.language, str)
            else list(best_parsed.language)
        )
        movie.languages_json = json.dumps(langs)


def _rename_symlink_if_needed(
    movie: MovieModel, owner: MoviePartModel | MovieVersionModel | None = None
) -> None:
    """
    Renomme le symlink vidéo si le titre ou l'année a changé.

    ``owner`` désigne la partie ou la version qui porte le symlink ; à défaut,
    celui de la fiche.
    """
    owner = owner or movie
    import re

    if not owner.symlink_path:
        return
    old_symlink = Path(owner.symlink_path)
    if not old_symlink.is_symlink():
        return

    from ....services.renamer import sanitize_for_filesystem

    ext = old_symlink.suffix
    stem = old_symlink.stem

    # Extraire le suffixe technique en retirant "Titre (Année)" du début
    # Format attendu : "Titre (Année) Tech Tech Tech"
    tech_suffix = ""
    match = re.match(r"^.+?\(\d{4}\)\s*(.*)$", stem)
    if match:
        tech_suffix = match.group(1).strip()

    # Construire le nouveau nom
    name_parts = [sanitize_for_filesystem(movie.title)]
    if movie.year:
        name_parts.append(f"({movie.year})")
    if tech_suffix:
        name_parts.append(tech_suffix)
    new_name = " ".join(name_parts) + ext

    if new_name == old_symlink.name:
        return

    new_symlink = old_symlink.parent / new_name
    if new_symlink.exists():
        logger.warning(
            "Renommage symlink impossible, cible existe déjà : {}", new_symlink
        )
        return

    try:
        old_symlink.rename(new_symlink)
        owner.symlink_path = str(new_symlink)
        logger.info("Symlink renommé : {} → {}", old_symlink.name, new_name)
    except OSError as e:
        logger.error("Erreur renommage symlink : {}", e)


_PLACEHOLDER_EPISODE_TITLE = re.compile(r"^[ée]pisode\s+\d+$", re.IGNORECASE)


def _is_placeholder_episode_title(title: str | None) -> bool:
    """Vrai si le titre n'est qu'un gabarit numéroté (« Épisode 7 »), pas un vrai titre."""
    if not title:
        return True
    return bool(_PLACEHOLDER_EPISODE_TITLE.match(title.strip()))


async def _refresh_episode_titles(
    session, series: SeriesModel, tmdb_id: str, tmdb_client, tvdb_client
) -> int:
    """
    Met à jour les titres des épisodes après une ré-association.

    TMDB est la source primaire. Pour certaines séries il ne renvoie en fr-FR
    qu'un gabarit « Épisode N » : TVDB sert alors de repli, car il possède
    souvent les titres français. Un appel TVDB n'est fait que si au moins un
    titre reste en gabarit.

    Args:
        session: session SQLModel active.
        series: la série ré-associée (``tvdb_id`` déjà résolu si possible).
        tmdb_id: ID TMDB de la nouvelle fiche.
        tmdb_client: client TMDB (pour la clé d'API).
        tvdb_client: client TVDB exposant ``get_all_episodes(series_id)``.

    Returns:
        Le nombre d'épisodes dont le titre a changé.
    """
    import httpx

    episodes = session.exec(
        select(EpisodeModel).where(EpisodeModel.series_id == series.id)
    ).all()
    if not episodes:
        return 0

    new_titles: dict[int, str] = {}
    placeholders: list[EpisodeModel] = []

    async with httpx.AsyncClient(timeout=15.0) as http:
        for ep in episodes:
            if ep.season_number is None or ep.episode_number is None:
                continue
            title = None
            try:
                resp = await http.get(
                    f"https://api.themoviedb.org/3/tv/{tmdb_id}"
                    f"/season/{ep.season_number}"
                    f"/episode/{ep.episode_number}",
                    params={"api_key": tmdb_client._api_key, "language": "fr-FR"},
                )
                if resp.status_code == 200:
                    title = resp.json().get("name")
            except Exception:
                pass

            if _is_placeholder_episode_title(title):
                placeholders.append(ep)
            if title:
                new_titles[ep.id] = title

    # Repli TVDB pour les titres restés en gabarit (ou absents de TMDB).
    if placeholders and series.tvdb_id:
        try:
            tvdb_episodes = await tvdb_client.get_all_episodes(str(series.tvdb_id))
            by_key = {
                (e.season_number, e.episode_number): e.title for e in tvdb_episodes
            }
            for ep in placeholders:
                tvdb_title = by_key.get((ep.season_number, ep.episode_number))
                if tvdb_title and not _is_placeholder_episode_title(tvdb_title):
                    new_titles[ep.id] = tvdb_title
        except Exception as e:
            logger.warning(
                "Titres d'épisodes non complétés via TVDB pour '{}' : {}",
                series.title,
                e,
            )

    updated = 0
    for ep in episodes:
        title = new_titles.get(ep.id)
        if title and title != ep.title:
            ep.title = title
            session.add(ep)
            updated += 1
    if updated:
        session.commit()

    return updated


def _rename_series_files(session, series: SeriesModel, media_info_extractor) -> int:
    """
    Réaligne fichiers et symlinks des épisodes sur le titre/année de la fiche.

    Best-effort : une erreur disque (NAS injoignable, droits) est journalisée
    sans faire échouer la ré-association, déjà enregistrée en base.

    Returns:
        Le nombre de fichiers effectivement renommés.
    """
    from ....services.series_renamer import SeriesRenamer

    try:
        outcomes = SeriesRenamer(session, media_info_extractor).rename_series(
            series.id, dry_run=False
        )
    except Exception as e:
        logger.warning(
            "Fichiers non réalignés après ré-association de '{}' : {}",
            series.title,
            e,
        )
        return 0

    renamed = sum(1 for o in outcomes if o.status == "renamed")
    for outcome in outcomes:
        if outcome.status not in ("renamed", "already_canonical"):
            logger.warning(
                "Épisode {} non renommé ({}) : {}",
                outcome.episode_id,
                outcome.status,
                outcome.reason or outcome.old_name,
            )
    if renamed:
        logger.info(
            "Ré-association '{}' : {} fichier(s) d'épisode réaligné(s)",
            series.title,
            renamed,
        )
    return renamed


async def _refresh_series_completeness(
    session, series: SeriesModel, tvdb_client, today: date
) -> None:
    """
    Recalcule le verdict de complétude après une ré-association de série.

    L'ancien verdict portait sur la mauvaise fiche : il doit disparaître.
    Le ``tvdb_id`` ayant été invalidé, on tente de le retrouver via l'IMDb ID
    de la nouvelle fiche. Sans ID TVDB — ou si TVDB est injoignable — la série
    redevient « non vérifiable » et le drapeau « incomplet » est effacé.
    """
    from ....services.completeness.completeness_checker import (
        CompletenessChecker,
        check_series_model,
    )

    try:
        if series.imdb_id:
            resolved = await tvdb_client.find_series_id_by_imdb_id(series.imdb_id)
            series.tvdb_id = int(resolved) if resolved else None
        await check_series_model(
            session, CompletenessChecker(tvdb_client), series, today
        )
    except Exception as e:
        logger.warning(
            "Complétude non recalculée après ré-association de '{}' : {}",
            series.title,
            e,
        )
        series.completeness_status = None
        series.completeness_checked_at = utcnow()
        series.completeness_missing_json = None
        session.add(series)
        session.commit()


router = APIRouter()


@router.get("/movies/{movie_id}/reassociate")
async def movie_reassociate_overlay(request: Request, movie_id: int):
    """Retourne le fragment HTML de l'overlay de recherche pour un film."""
    session = next(get_session())
    try:
        movie = session.get(MovieModel, movie_id)
        if not movie:
            return HTMLResponse("<p>Film non trouvé</p>", status_code=404)
    finally:
        session.close()

    # Duree reelle du fichier via mediainfo (pas la duree TMDB en DB)
    file_duration = _get_file_duration(movie)

    return templates.TemplateResponse(
        request,
        "library/_reassociate_overlay.html",
        {
            "entity_id": movie_id,
            "entity_type": "movie",
            "title": movie.title,
            "year": movie.year,
            "current_tmdb_id": movie.tmdb_id,
            "local_duration_seconds": file_duration,
            "sample_file_path": movie.file_path,
        },
    )


@router.get("/movies/{movie_id}/reassociate/search")
async def movie_reassociate_search(request: Request, movie_id: int, q: str = ""):
    """Recherche TMDB films et retourne les resultats enrichis."""
    if not q.strip():
        return HTMLResponse("<p class='reassociate-empty'>Saisissez un titre</p>")

    container = request.app.state.container
    tmdb_client = container.tmdb_client()

    # Recuperer le film en DB
    session = next(get_session())
    try:
        movie = session.get(MovieModel, movie_id)
        current_tmdb_id = movie.tmdb_id if movie else None
    finally:
        session.close()

    # Duree reelle du fichier via mediainfo (seule source fiable)
    local_duration = _get_file_duration(movie) if movie else None

    # Recherche TMDB (combinée) :
    # - Requête brute
    # - Variante apostrophes → espace (si applicable)
    # - Requête avec année DB du film si disponible (TMDB parse l'année
    #   dans le texte et remonte les films peu populaires — ex: Lamb 2021
    #   islandais, pop 2.5 noyé dans 20+ homonymes)
    results = await tmdb_client.search(q)
    seen_ids = {r.id for r in results}

    if any(c in q for c in "'’`´"):
        q_alt = q.translate({ord(c): " " for c in "'’`´"})
        q_alt = " ".join(q_alt.split())
        if q_alt and q_alt.lower() != q.lower():
            for r in await tmdb_client.search(q_alt):
                if r.id not in seen_ids:
                    results.append(r)
                    seen_ids.add(r.id)

    if movie and movie.year:
        year_query = f"{q} {movie.year}"
        for r in await tmdb_client.search(year_query):
            if r.id not in seen_ids:
                results.append(r)
                seen_ids.add(r.id)

    # Enrichir chaque resultat (max 15) avec les details
    candidates = []
    for sr in results[:15]:
        details = await tmdb_client.get_details(sr.id)
        indicator = _duration_indicator(
            local_duration, details.duration_seconds if details else None
        )
        candidates.append(
            {
                "tmdb_id": sr.id,
                "title": details.title if details else sr.title,
                "original_title": details.original_title
                if details
                else sr.original_title,
                "year": details.year if details else sr.year,
                "overview": details.overview if details else None,
                "poster_url": _poster_url(details.poster_url)
                if details and details.poster_url
                else None,
                "director": details.director if details else None,
                "tmdb_duration": _format_duration(details.duration_seconds)
                if details and details.duration_seconds
                else None,
                "tmdb_duration_seconds": details.duration_seconds if details else None,
                "duration_indicator": indicator,
                "is_current": str(current_tmdb_id) == sr.id
                if current_tmdb_id
                else False,
            }
        )

    # Trier par pertinence : ecart de duree le plus faible en premier
    if local_duration:
        candidates.sort(
            key=lambda c: abs((c["tmdb_duration_seconds"] or 999999) - local_duration)
        )

    return templates.TemplateResponse(
        request,
        "library/_reassociate_results.html",
        {
            "candidates": candidates,
            "entity_id": movie_id,
            "entity_type": "movie",
            "local_duration": _format_duration(local_duration),
            "local_duration_seconds": local_duration,
        },
    )


@router.get("/movies/{movie_id}/reassociate/search-id")
async def movie_reassociate_search_by_id(
    request: Request,
    movie_id: int,
    id_type: ExternalIdType = Query(...),
    id_value: str = Query(...),
):
    """Recherche par ID externe (TMDB/TVDB/IMDB) pour ré-association film."""
    container = request.app.state.container
    validation_service = container.validation_service()

    details, problem = await lookup_external_id(validation_service, id_type, id_value)
    if details is not None and (details.is_tv or id_type == "tvdb"):
        details, problem = None, "Cet ID désigne une série, pas un film."

    if details is None:
        return HTMLResponse(f'<p class="reassociate-empty">{problem}</p>')

    # Récupérer la durée locale et le tmdb_id actuel
    session = next(get_session())
    try:
        movie = session.get(MovieModel, movie_id)
        current_tmdb_id = movie.tmdb_id if movie else None
    finally:
        session.close()

    local_duration = _get_file_duration(movie) if movie else None
    indicator = _duration_indicator(
        local_duration, details.duration_seconds if details else None
    )

    candidates = [
        {
            "tmdb_id": details.id,
            "title": details.title,
            "original_title": details.original_title,
            "year": details.year,
            "overview": details.overview,
            "poster_url": _poster_url(details.poster_url)
            if details.poster_url
            else None,
            "director": details.director,
            "tmdb_duration": _format_duration(details.duration_seconds)
            if details.duration_seconds
            else None,
            "tmdb_duration_seconds": details.duration_seconds,
            "duration_indicator": indicator,
            "is_current": str(current_tmdb_id) == str(details.id)
            if current_tmdb_id
            else False,
        }
    ]

    return templates.TemplateResponse(
        request,
        "library/_reassociate_results.html",
        {
            "candidates": candidates,
            "entity_id": movie_id,
            "entity_type": "movie",
            "local_duration": _format_duration(local_duration),
            "local_duration_seconds": local_duration,
        },
    )


@router.post("/movies/{movie_id}/reassociate")
async def movie_reassociate_apply(
    request: Request,
    movie_id: int,
    tmdb_id: str = Form(...),
):
    """Applique la re-association d'un film avec un nouveau resultat TMDB."""
    if (denied := master_only(request)) is not None:
        return denied
    container = request.app.state.container
    tmdb_client = container.tmdb_client()

    # Recuperer les details complets
    details = await tmdb_client.get_details(tmdb_id)
    if not details:
        return HTMLResponse("<p>Résultat TMDB non trouvé</p>", status_code=404)

    # Recuperer l'imdb_id
    ext_ids = await tmdb_client.get_external_ids(tmdb_id)
    imdb_id = ext_ids.get("imdb_id") if ext_ids else None

    # Mettre a jour le MovieModel
    session = next(get_session())
    try:
        movie = session.get(MovieModel, movie_id)
        if not movie:
            return HTMLResponse("<p>Film non trouvé</p>", status_code=404)

        movie.tmdb_id = int(tmdb_id)
        movie.imdb_id = imdb_id
        movie.title = details.title
        movie.original_title = details.original_title
        movie.year = details.year
        movie.genres_json = json.dumps(list(details.genres)) if details.genres else None
        movie.duration_seconds = details.duration_seconds
        # Phase 42-02 : les overrides manuels priment sur la ré-association
        if not movie.preserve_overrides:
            movie.overview = details.overview
            movie.poster_path = details.poster_url
            movie.director = details.director
            movie.cast_json = json.dumps(list(details.cast)) if details.cast else None
        movie.vote_average = details.vote_average
        movie.vote_count = details.vote_count
        # Réinitialiser les champs collection selon le nouveau film TMDB
        # Sentinel : 0 = vérifié, pas de collection
        movie.collection_id = (
            details.collection_id if details.collection_id is not None else 0
        )
        movie.collection_name = details.collection_name
        movie.updated_at = utcnow()

        # Tenter de relier le fichier physique via le symlink video/
        if not movie.file_path:
            file_info = _find_movie_file(details.title, details.year)
            if file_info:
                movie.file_path = file_info.get("storage_path") or file_info.get(
                    "symlink_path"
                )

        # Peupler les métadonnées techniques si manquantes
        _populate_tech_from_filename(movie)

        # Renommer le symlink si titre/année a changé
        _rename_symlink_if_needed(movie)
        for model in (MoviePartModel, MovieVersionModel):
            for owner in session.exec(
                select(model).where(model.movie_id == movie.id)
            ).all():
                _rename_symlink_if_needed(movie, owner)
                session.add(owner)

        # Marquer comme confirmé (exclure des futurs scans qualité)
        existing = session.exec(
            select(ConfirmedAssociationModel).where(
                ConfirmedAssociationModel.entity_type == "movie",
                ConfirmedAssociationModel.entity_id == movie_id,
            )
        ).first()
        if not existing:
            session.add(
                ConfirmedAssociationModel(
                    entity_type="movie",
                    entity_id=movie_id,
                )
            )

        session.add(movie)
        session.commit()
    finally:
        session.close()

    _remove_from_quality_cache("movie", movie_id)

    response = Response(status_code=200)
    response.headers["HX-Redirect"] = f"/library/movies/{movie_id}"
    return response


@router.get("/series/{series_id}/reassociate")
async def series_reassociate_overlay(request: Request, series_id: int):
    """Retourne le fragment HTML de l'overlay de recherche pour une serie."""
    session = next(get_session())
    try:
        series = session.get(SeriesModel, series_id)
        if not series:
            return HTMLResponse("<p>Série non trouvée</p>", status_code=404)
    finally:
        session.close()

    local_seasons, local_episodes = _get_local_series_counts(series_id)

    # Récupérer le file_path du premier épisode pour identification
    session2 = next(get_session())
    try:
        from sqlmodel import select

        first_ep = session2.exec(
            select(EpisodeModel)
            .where(EpisodeModel.series_id == series_id)
            .where(EpisodeModel.file_path.is_not(None))  # type: ignore[union-attr]
            .order_by(EpisodeModel.season_number, EpisodeModel.episode_number)
            .limit(1)
        ).first()
        sample_file_path = first_ep.file_path if first_ep else None
    finally:
        session2.close()

    return templates.TemplateResponse(
        request,
        "library/_reassociate_overlay.html",
        {
            "entity_id": series_id,
            "entity_type": "series",
            "title": series.title,
            "year": series.year,
            "current_tmdb_id": series.tmdb_id,
            "local_duration_seconds": None,
            "local_seasons": local_seasons,
            "local_episodes": local_episodes,
            "sample_file_path": sample_file_path,
        },
    )


@router.get("/series/{series_id}/reassociate/search")
async def series_reassociate_search(request: Request, series_id: int, q: str = ""):
    """Recherche TMDB series et retourne les resultats enrichis."""
    if not q.strip():
        return HTMLResponse("<p class='reassociate-empty'>Saisissez un titre</p>")

    container = request.app.state.container
    tmdb_client = container.tmdb_client()

    # Recuperer le tmdb_id actuel pour marquage
    session = next(get_session())
    try:
        series = session.get(SeriesModel, series_id)
        current_tmdb_id = series.tmdb_id if series else None
    finally:
        session.close()

    # Compter saisons/episodes locaux
    local_seasons, local_episodes = _get_local_series_counts(series_id)

    # Recherche TMDB TV
    results = await tmdb_client.search_tv(q)

    # Enrichir chaque resultat avec les details
    candidates = []
    for sr in results[:8]:
        details = await tmdb_client.get_tv_details(sr.id)

        # Recuperer number_of_seasons / number_of_episodes via appel brut
        # (non expose par MediaDetails, on accede au cache TMDB)
        nb_seasons = None
        nb_episodes = None
        try:
            client = tmdb_client._get_client()
            from ....adapters.api.retry import request_with_retry

            resp = await request_with_retry(
                client, "GET", f"/tv/{sr.id}", params={"language": "fr-FR"}
            )
            tv_data = resp.json()
            nb_seasons = tv_data.get("number_of_seasons")
            nb_episodes = tv_data.get("number_of_episodes")
        except Exception:
            pass

        indicator = _series_indicator(
            local_seasons, local_episodes, nb_seasons, nb_episodes
        )

        candidates.append(
            {
                "tmdb_id": sr.id,
                "title": details.title if details else sr.title,
                "original_title": details.original_title
                if details
                else sr.original_title,
                "year": details.year if details else sr.year,
                "overview": details.overview if details else None,
                "poster_url": _poster_url(details.poster_url)
                if details and details.poster_url
                else None,
                "director": details.director if details else None,
                "nb_seasons": nb_seasons,
                "nb_episodes": nb_episodes,
                "series_indicator": indicator,
                "is_current": str(current_tmdb_id) == sr.id
                if current_tmdb_id
                else False,
            }
        )

    # Trier par proximite du nombre d'episodes
    if local_episodes:
        candidates.sort(key=lambda c: abs((c["nb_episodes"] or 9999) - local_episodes))

    return templates.TemplateResponse(
        request,
        "library/_reassociate_results.html",
        {
            "candidates": candidates,
            "entity_id": series_id,
            "entity_type": "series",
            "local_duration": None,
            "local_duration_seconds": None,
            "local_seasons": local_seasons,
            "local_episodes": local_episodes,
        },
    )


@router.get("/series/{series_id}/reassociate/search-id")
async def series_reassociate_search_by_id(
    request: Request,
    series_id: int,
    id_type: ExternalIdType = Query(...),
    id_value: str = Query(...),
):
    """Recherche par ID externe (TMDB/TVDB/IMDB) pour ré-association série."""
    container = request.app.state.container
    validation_service = container.validation_service()

    details, problem = await lookup_external_id(
        validation_service, id_type, id_value, is_series=True
    )

    if details is None:
        return HTMLResponse(f'<p class="reassociate-empty">{problem}</p>')

    # Récupérer le tmdb_id actuel et les stats locales
    session = next(get_session())
    try:
        series = session.get(SeriesModel, series_id)
        current_tmdb_id = series.tmdb_id if series else None
    finally:
        session.close()

    local_seasons, local_episodes = _get_local_series_counts(series_id)

    # Récupérer nombre de saisons/épisodes TMDB
    nb_seasons = None
    nb_episodes = None
    try:
        tmdb_client = container.tmdb_client()
        client = tmdb_client._get_client()
        from ....adapters.api.retry import request_with_retry

        resp = await request_with_retry(
            client, "GET", f"/tv/{details.id}", params={"language": "fr-FR"}
        )
        tv_data = resp.json()
        nb_seasons = tv_data.get("number_of_seasons")
        nb_episodes = tv_data.get("number_of_episodes")
    except Exception:
        pass

    indicator = _series_indicator(
        local_seasons, local_episodes, nb_seasons, nb_episodes
    )

    candidates = [
        {
            "tmdb_id": details.id,
            "title": details.title,
            "original_title": details.original_title,
            "year": details.year,
            "overview": details.overview,
            "poster_url": _poster_url(details.poster_url)
            if details.poster_url
            else None,
            "director": details.director,
            "nb_seasons": nb_seasons,
            "nb_episodes": nb_episodes,
            "series_indicator": indicator,
            "is_current": str(current_tmdb_id) == str(details.id)
            if current_tmdb_id
            else False,
        }
    ]

    return templates.TemplateResponse(
        request,
        "library/_reassociate_results.html",
        {
            "candidates": candidates,
            "entity_id": series_id,
            "entity_type": "series",
            "local_duration": None,
            "local_duration_seconds": None,
            "local_seasons": local_seasons,
            "local_episodes": local_episodes,
        },
    )


def _reassociate_to_existing_series(
    session, series: SeriesModel, existing: SeriesModel, file_system
) -> Response:
    """
    Ré-association vers une série déjà présente sous une autre fiche.

    Fiche sans fichier (fantôme) : elle n'apporte rien, on la met à la
    corbeille et on bascule sur la fiche existante. Fiche avec fichiers :
    refus, l'utilisateur passe par la fusion de fiches (``series_merge``).
    """
    from .delete import _delete_series_record, _series_is_phantom

    existing_url = f"/library/series/{existing.id}"
    year = f" ({existing.year})" if existing.year else ""
    if not _series_is_phantom(session, series.id):
        return HTMLResponse(
            f"La série « {html.escape(existing.title)}{year} » existe déjà sous une autre "
            f'fiche : <a href="{existing_url}">ouvrir la fiche existante</a>. '
            "Ré-association refusée pour ne pas créer de doublon : réunir les "
            "deux fiches via « Fusionner » dans la bibliothèque."
        )

    logger.info(
        "Ré-association de la fiche fantôme '{}' (id {}) vers la fiche "
        "existante '{}' (id {}) : fiche fantôme mise à la corbeille",
        series.title,
        series.id,
        existing.title,
        existing.id,
    )
    phantom_id = series.id
    _delete_series_record(session, series, file_system, "reassociate_duplicate")
    session.commit()
    _remove_from_quality_cache("series", phantom_id)

    response = Response(status_code=200)
    response.headers["HX-Redirect"] = existing_url
    return response


@router.post("/series/{series_id}/reassociate")
async def series_reassociate_apply(
    request: Request,
    series_id: int,
    tmdb_id: str = Form(...),
):
    """Applique la re-association d'une serie avec un nouveau resultat TMDB."""
    if (denied := master_only(request)) is not None:
        return denied
    container = request.app.state.container
    tmdb_client = container.tmdb_client()

    # Recuperer les details complets
    details = await tmdb_client.get_tv_details(tmdb_id)
    if not details:
        return HTMLResponse("<p>Résultat TMDB non trouvé</p>", status_code=404)

    # Recuperer l'imdb_id
    ext_ids = await tmdb_client.get_tv_external_ids(tmdb_id)
    imdb_id = ext_ids.get("imdb_id") if ext_ids else None

    # Mettre a jour le SeriesModel
    session = next(get_session())
    try:
        series = session.get(SeriesModel, series_id)
        if not series:
            return HTMLResponse("<p>Série non trouvée</p>", status_code=404)

        # La cible est déjà une autre fiche de la bibliothèque : ne pas créer
        # de doublon (deux fiches pour une même série, l'une « incomplète »).
        duplicate = session.exec(
            select(SeriesModel).where(
                SeriesModel.tmdb_id == int(tmdb_id), SeriesModel.id != series_id
            )
        ).first()
        if duplicate:
            return _reassociate_to_existing_series(
                session, series, duplicate, container.file_system()
            )

        series.tmdb_id = int(tmdb_id)
        series.imdb_id = imdb_id
        series.tvdb_id = (
            None  # L'association change, l'ancien tvdb_id n'est plus valide
        )
        series.title = details.title
        series.original_title = details.original_title
        series.year = details.year
        series.genres_json = (
            json.dumps(list(details.genres)) if details.genres else None
        )
        # Phase 42-02 : les overrides manuels priment sur la ré-association
        if not series.preserve_overrides:
            series.overview = details.overview
            series.poster_path = details.poster_url
            series.director = details.director
            series.cast_json = json.dumps(list(details.cast)) if details.cast else None
        series.vote_average = details.vote_average
        series.vote_count = details.vote_count
        series.updated_at = utcnow()

        # Marquer comme confirmé (exclure des futurs scans qualité)
        existing = session.exec(
            select(ConfirmedAssociationModel).where(
                ConfirmedAssociationModel.entity_type == "series",
                ConfirmedAssociationModel.entity_id == series_id,
            )
        ).first()
        if not existing:
            session.add(
                ConfirmedAssociationModel(
                    entity_type="series",
                    entity_id=series_id,
                )
            )

        session.add(series)
        session.commit()

        # L'ancien verdict de complétude portait sur la mauvaise fiche.
        # Passe en premier : c'est elle qui re-résout le tvdb_id, dont le
        # rafraîchissement des titres a besoin comme source de repli.
        tvdb_client = container.tvdb_client()
        await _refresh_series_completeness(session, series, tvdb_client, date.today())

        # Titres des épisodes : TMDB en primaire, TVDB en repli.
        await _refresh_episode_titles(
            session, series, tmdb_id, tmdb_client, tvdb_client
        )

        # Les fichiers portent encore le nom de l'ancienne association.
        await asyncio.to_thread(
            _rename_series_files, session, series, container.media_info_extractor()
        )
    finally:
        session.close()

    _remove_from_quality_cache("series", series_id)

    response = Response(status_code=200)
    response.headers["HX-Redirect"] = f"/library/series/{series_id}"
    return response
