"""Service de suivi par spectateur : Vu, notes, liste « À voir » et reprise de lecture."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

from sqlmodel import Session, select

from src.config import Settings
from src.infrastructure.persistence.models import (
    EpisodeModel,
    MovieModel,
    SeriesModel,
    ViewerStateModel,
)
from src.utils.helpers import utcnow

# Seuil minimal de sauvegarde de position (évite d'enregistrer les faux départs)
MIN_RESUME_SECONDS = 30
# Seuil d'avancement au-delà duquel le média est automatiquement marqué Vu
AUTO_WATCHED_RATIO = 0.90


@dataclass
class SeriesProgress:
    """Synthèse de progression d'un spectateur sur une série."""

    watched_count: int
    total_count: int
    episode_states: dict[int, ViewerStateModel]
    resume_episode: EpisodeModel | None = None
    resume_position_seconds: int = 0
    next_episode: EpisodeModel | None = None

    @property
    def percent(self) -> int:
        if self.total_count <= 0:
            return 0
        return int(round(100 * self.watched_count / self.total_count))


@dataclass
class UpNextSeries:
    """Série entamée dont un épisode suivant est disponible (zone « Lectures en cours »)."""

    series_id: int
    next_episode_id: int
    next_episode_code: str
    next_episode_title: str
    watched_count: int
    total_count: int
    last_activity_at: datetime


def format_timestamp(seconds: int | None) -> str:
    """Formate une durée en secondes sous forme MM:SS ou H:MM:SS."""
    total = max(0, int(seconds or 0))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _is_default_viewer(viewer_name: str) -> bool:
    return viewer_name == Settings().default_viewer_profile


def _load_existing_state(
    session: Session, viewer_name: str, entity_type: str, entity_id: int
) -> ViewerStateModel | None:
    return session.exec(
        select(ViewerStateModel).where(
            ViewerStateModel.viewer_name == viewer_name,
            ViewerStateModel.entity_type == entity_type,
            ViewerStateModel.entity_id == entity_id,
        )
    ).first()


def _legacy_seed_for_default(
    session: Session, viewer_name: str, entity_type: str, entity_id: int
) -> tuple[bool, int | None]:
    """Lit les colonnes historiques watched/personal_rating pour le profil par défaut."""
    if not _is_default_viewer(viewer_name):
        return False, None
    if entity_type == "movie":
        movie = session.get(MovieModel, entity_id)
        if movie is not None:
            return bool(movie.watched), movie.personal_rating
    elif entity_type == "series":
        series = session.get(SeriesModel, entity_id)
        if series is not None:
            return bool(series.watched), series.personal_rating
    return False, None


def _mirror_to_legacy(
    session: Session,
    viewer_name: str,
    entity_type: str,
    entity_id: int,
    *,
    watched: bool | None = None,
    personal_rating: int | None = None,
    update_rating: bool = False,
) -> None:
    """Maintient MovieModel/SeriesModel synchronisés pour le profil par défaut."""
    if not _is_default_viewer(viewer_name):
        return
    target: MovieModel | SeriesModel | None = None
    if entity_type == "movie":
        target = session.get(MovieModel, entity_id)
    elif entity_type == "series":
        target = session.get(SeriesModel, entity_id)
    if target is None:
        return
    if watched is not None:
        target.watched = watched
    if update_rating:
        target.personal_rating = personal_rating
    session.add(target)


def _get_or_create_state(
    session: Session, viewer_name: str, entity_type: str, entity_id: int
) -> ViewerStateModel:
    state = _load_existing_state(session, viewer_name, entity_type, entity_id)
    if state is not None:
        return state
    legacy_watched, legacy_rating = _legacy_seed_for_default(
        session, viewer_name, entity_type, entity_id
    )
    state = ViewerStateModel(
        viewer_name=viewer_name,
        entity_type=entity_type,
        entity_id=entity_id,
        watched=legacy_watched,
        personal_rating=legacy_rating,
        updated_at=utcnow(),
    )
    session.add(state)
    return state


def get_state(
    session: Session, viewer_name: str, entity_type: str, entity_id: int
) -> ViewerStateModel:
    """Retourne l'état d'un spectateur sur une entité sans écrire en base."""
    state = _load_existing_state(session, viewer_name, entity_type, entity_id)
    if state is not None:
        return state
    legacy_watched, legacy_rating = _legacy_seed_for_default(
        session, viewer_name, entity_type, entity_id
    )
    return ViewerStateModel(
        viewer_name=viewer_name,
        entity_type=entity_type,
        entity_id=entity_id,
        watched=legacy_watched,
        personal_rating=legacy_rating,
    )


def get_states_map(
    session: Session,
    viewer_name: str,
    entity_type: str,
    entity_ids: Iterable[int],
) -> dict[int, ViewerStateModel]:
    """Charge en un seul SELECT les états d'un spectateur pour un lot d'entités."""
    ids = [int(i) for i in entity_ids if i is not None]
    if not ids:
        return {}
    rows = session.exec(
        select(ViewerStateModel).where(
            ViewerStateModel.viewer_name == viewer_name,
            ViewerStateModel.entity_type == entity_type,
            ViewerStateModel.entity_id.in_(ids),
        )
    ).all()
    return {row.entity_id: row for row in rows}


def _set_all_series_episodes_watched(
    session: Session,
    viewer_name: str,
    series_id: int,
    watched: bool,
    now,
) -> None:
    """Propage le statut Vu/Non-vu d'une série à tous ses épisodes."""
    episodes = session.exec(
        select(EpisodeModel).where(EpisodeModel.series_id == series_id)
    ).all()
    if not episodes:
        return
    ep_ids = [ep.id for ep in episodes if ep.id is not None]
    existing = get_states_map(session, viewer_name, "episode", ep_ids)
    for eid in ep_ids:
        ep_state = existing.get(eid)
        if ep_state is None:
            ep_state = ViewerStateModel(
                viewer_name=viewer_name,
                entity_type="episode",
                entity_id=eid,
            )
        ep_state.watched = watched
        ep_state.watched_at = now if watched else None
        if watched:
            ep_state.position_seconds = 0
        ep_state.updated_at = now
        session.add(ep_state)


def _sync_series_watched_from_episodes(
    session: Session, viewer_name: str, series_id: int, now
) -> None:
    """Synchronise le statut Vu d'une série à partir de ses épisodes principaux."""
    episodes = session.exec(
        select(EpisodeModel).where(
            EpisodeModel.series_id == series_id,
            EpisodeModel.is_extra == False,  # noqa: E712
        )
    ).all()
    if not episodes:
        return
    ep_ids = [ep.id for ep in episodes if ep.id is not None]
    existing = get_states_map(session, viewer_name, "episode", ep_ids)
    all_watched = all(
        existing.get(eid) is not None and existing[eid].watched for eid in ep_ids
    )
    series_state = _get_or_create_state(session, viewer_name, "series", series_id)
    if series_state.watched != all_watched:
        series_state.watched = all_watched
        series_state.watched_at = now if all_watched else None
        series_state.updated_at = now
        session.add(series_state)
        _mirror_to_legacy(
            session, viewer_name, "series", series_id, watched=all_watched
        )


def toggle_watched(
    session: Session, viewer_name: str, entity_type: str, entity_id: int
) -> ViewerStateModel:
    """Bascule le statut Vu d'un film, d'une série ou d'un épisode.

    Sur une série, propage la bascule à tous les épisodes de toutes les saisons.
    Sur un épisode, synchronise automatiquement le statut Vu de la série parente.
    """
    state = _get_or_create_state(session, viewer_name, entity_type, entity_id)
    now = utcnow()
    state.watched = not state.watched
    state.watched_at = now if state.watched else None
    if state.watched:
        state.position_seconds = 0
    state.updated_at = now
    session.add(state)
    _mirror_to_legacy(
        session, viewer_name, entity_type, entity_id, watched=state.watched
    )
    if entity_type == "series":
        _set_all_series_episodes_watched(
            session, viewer_name, entity_id, state.watched, now
        )
    elif entity_type == "episode":
        session.flush()
        ep = session.get(EpisodeModel, entity_id)
        if ep is not None and ep.series_id is not None:
            _sync_series_watched_from_episodes(session, viewer_name, ep.series_id, now)
    session.commit()
    session.refresh(state)
    return state


def toggle_season_watched(
    session: Session, viewer_name: str, series_id: int, season_number: int
) -> bool:
    """Bascule tous les épisodes d'une saison en Vu (ou Non-vu si déjà tous vus).

    Retourne ``True`` si la saison est désormais entièrement vue, ``False`` sinon.
    """
    episodes = session.exec(
        select(EpisodeModel).where(
            EpisodeModel.series_id == series_id,
            EpisodeModel.season_number == season_number,
        )
    ).all()
    if not episodes:
        return False
    ep_ids = [ep.id for ep in episodes if ep.id is not None]
    existing = get_states_map(session, viewer_name, "episode", ep_ids)
    all_already_watched = all(
        existing.get(eid) is not None and existing[eid].watched for eid in ep_ids
    )
    target_watched = not all_already_watched
    now = utcnow()
    for eid in ep_ids:
        state = existing.get(eid)
        if state is None:
            state = ViewerStateModel(
                viewer_name=viewer_name,
                entity_type="episode",
                entity_id=eid,
            )
        state.watched = target_watched
        state.watched_at = now if target_watched else None
        if target_watched:
            state.position_seconds = 0
        state.updated_at = now
        session.add(state)
    session.flush()
    _sync_series_watched_from_episodes(session, viewer_name, series_id, now)
    session.commit()
    return target_watched


def set_rating(
    session: Session,
    viewer_name: str,
    entity_type: str,
    entity_id: int,
    rating: int,
) -> ViewerStateModel:
    """Attribue (ou retire si identique) une note personnelle de 1 à 5."""
    state = _get_or_create_state(session, viewer_name, entity_type, entity_id)
    now = utcnow()
    if state.personal_rating == rating:
        state.personal_rating = None
    else:
        state.personal_rating = rating
        # Noter un média implique qu'on l'a vu
        if not state.watched:
            state.watched = True
            state.watched_at = now
    state.updated_at = now
    session.add(state)
    _mirror_to_legacy(
        session,
        viewer_name,
        entity_type,
        entity_id,
        watched=state.watched,
        personal_rating=state.personal_rating,
        update_rating=True,
    )
    session.commit()
    session.refresh(state)
    return state


def toggle_watchlist(
    session: Session, viewer_name: str, entity_type: str, entity_id: int
) -> ViewerStateModel:
    """Ajoute ou retire un film/une série de la liste « À voir » du spectateur."""
    state = _get_or_create_state(session, viewer_name, entity_type, entity_id)
    state.in_watchlist = not state.in_watchlist
    state.updated_at = utcnow()
    session.add(state)
    session.commit()
    session.refresh(state)
    return state


def save_playback_position(
    session: Session,
    viewer_name: str,
    entity_type: str,
    entity_id: int,
    position_seconds: int,
    duration_seconds: int | None = None,
) -> ViewerStateModel:
    """Enregistre la position de lecture avec seuils automatiques.

    - ``>= 90 %`` de ``duration_seconds`` : marque Vu et remet la position à 0.
    - ``< 30 s`` : enregistre ``position_seconds = 0`` (évite les faux départs).
    - Sinon : mémorise la position et met à jour ``last_played_at``.
    """
    state = _get_or_create_state(session, viewer_name, entity_type, entity_id)
    now = utcnow()
    pos = max(0, int(position_seconds))
    dur = (
        int(duration_seconds)
        if duration_seconds and duration_seconds > 0
        else state.duration_seconds
    )
    if dur:
        state.duration_seconds = dur

    auto_watched = bool(dur and dur > 0 and (pos / dur) >= AUTO_WATCHED_RATIO)
    if auto_watched:
        state.watched = True
        state.watched_at = now
        state.position_seconds = 0
        state.last_played_at = now
        _mirror_to_legacy(session, viewer_name, entity_type, entity_id, watched=True)
    elif pos < MIN_RESUME_SECONDS:
        state.position_seconds = 0
    else:
        state.position_seconds = pos
        state.last_played_at = now

    state.updated_at = now
    session.add(state)
    if auto_watched and entity_type == "episode":
        session.flush()
        ep = session.get(EpisodeModel, entity_id)
        if ep is not None and ep.series_id is not None:
            _sync_series_watched_from_episodes(session, viewer_name, ep.series_id, now)
    session.commit()
    session.refresh(state)
    return state


def clear_playback_position(
    session: Session, viewer_name: str, entity_type: str, entity_id: int
) -> ViewerStateModel:
    """Efface la position de reprise (ou masque une série « À suivre ») sans modifier Vu."""
    state = _get_or_create_state(session, viewer_name, entity_type, entity_id)
    now = utcnow()
    if entity_type == "series":
        # Marqueur de masquage jusqu'au prochain épisode vu (sans migration de schéma)
        state.position_seconds = -1
        state.last_played_at = now
    else:
        state.position_seconds = 0
    state.updated_at = now
    session.add(state)
    session.commit()
    session.refresh(state)
    return state


def get_series_progress(
    session: Session,
    viewer_name: str,
    series_id: int,
    episodes: list[EpisodeModel],
) -> SeriesProgress:
    """Calcule la progression d'un spectateur sur une série.

    Les bonus (``is_extra=True``) sont exclus du compteur principal mais
    leurs états individuels restent présents dans ``episode_states``.
    """
    ep_ids = [ep.id for ep in episodes if ep.id is not None]
    states = get_states_map(session, viewer_name, "episode", ep_ids)

    main_eps = sorted(
        [ep for ep in episodes if not getattr(ep, "is_extra", False)],
        key=lambda e: (e.season_number, e.episode_number),
    )
    watched_count = sum(
        1
        for ep in main_eps
        if ep.id is not None and ep.id in states and states[ep.id].watched
    )

    # Épisode en cours de lecture le plus récemment joué (position >= 30s)
    in_progress_candidates: list[tuple[EpisodeModel, ViewerStateModel]] = []
    for ep in main_eps:
        st = states.get(ep.id) if ep.id is not None else None
        if (
            st is not None
            and st.position_seconds >= MIN_RESUME_SECONDS
            and ep.file_path
        ):
            in_progress_candidates.append((ep, st))

    resume_ep: EpisodeModel | None = None
    resume_pos = 0
    if in_progress_candidates:
        in_progress_candidates.sort(
            key=lambda pair: (
                pair[1].last_played_at or pair[1].updated_at,
                pair[0].season_number,
                pair[0].episode_number,
            ),
            reverse=True,
        )
        resume_ep, resume_st = in_progress_candidates[0]
        resume_pos = resume_st.position_seconds

    # Prochain épisode non vu disposant d'un fichier
    next_ep: EpisodeModel | None = None
    for ep in main_eps:
        st = states.get(ep.id) if ep.id is not None else None
        is_watched = bool(st and st.watched)
        if not is_watched and ep.file_path:
            next_ep = ep
            break

    return SeriesProgress(
        watched_count=watched_count,
        total_count=len(main_eps),
        episode_states=states,
        resume_episode=resume_ep,
        resume_position_seconds=resume_pos,
        next_episode=next_ep,
    )


def list_in_progress(
    session: Session, viewer_name: str, limit: int = 12
) -> list[ViewerStateModel]:
    """Retourne les films et épisodes en cours de lecture (position >= 30s)."""
    stmt = (
        select(ViewerStateModel)
        .where(
            ViewerStateModel.viewer_name == viewer_name,
            ViewerStateModel.position_seconds >= MIN_RESUME_SECONDS,
            ViewerStateModel.entity_type.in_(["movie", "episode"]),
        )
        .order_by(ViewerStateModel.last_played_at.desc())
        .limit(limit)
    )
    return list(session.exec(stmt).all())


def list_up_next_series(
    session: Session,
    viewer_name: str,
    *,
    exclude_series_ids: set[int] | None = None,
    limit: int = 12,
) -> list[UpNextSeries]:
    """Retourne les séries entamées (≥ 1 épisode vu, prochain épisode disponible).

    Exclut :
    - les séries déjà représentées par un épisode en pause (``exclude_series_ids``) ;
    - les séries entièrement vues ;
    - les séries explicitement masquées via ``clear_playback_position("series", sid)``
      tant qu'aucun nouvel épisode n'a été vu depuis le masquage.
    """
    watched_ep_states = session.exec(
        select(ViewerStateModel).where(
            ViewerStateModel.viewer_name == viewer_name,
            ViewerStateModel.entity_type == "episode",
            ViewerStateModel.watched == True,  # noqa: E712
        )
    ).all()
    if not watched_ep_states:
        return []

    watched_ep_by_id = {st.entity_id: st for st in watched_ep_states}
    watched_eps = session.exec(
        select(EpisodeModel).where(EpisodeModel.id.in_(list(watched_ep_by_id)))
    ).all()

    excluded = exclude_series_ids or set()
    latest_by_series: dict[int, datetime] = {}
    for ep in watched_eps:
        if ep.series_id is None or ep.series_id in excluded:
            continue
        st = watched_ep_by_id.get(ep.id) if ep.id is not None else None
        if st is None:
            continue
        ts = st.last_played_at or st.watched_at or st.updated_at
        prev = latest_by_series.get(ep.series_id)
        if prev is None or (ts is not None and ts > prev):
            latest_by_series[ep.series_id] = ts

    if not latest_by_series:
        return []

    candidate_ids = list(latest_by_series.keys())
    series_states = get_states_map(session, viewer_name, "series", candidate_ids)

    filtered_ids: list[int] = []
    for sid in candidate_ids:
        sst = series_states.get(sid)
        if sst is not None:
            if sst.watched:
                continue
            if sst.position_seconds == -1:
                dismissed_at = sst.last_played_at or sst.updated_at
                if dismissed_at is not None and dismissed_at >= latest_by_series[sid]:
                    continue
        filtered_ids.append(sid)

    if not filtered_ids:
        return []

    all_main_eps = session.exec(
        select(EpisodeModel)
        .where(
            EpisodeModel.series_id.in_(filtered_ids),
            EpisodeModel.is_extra == False,  # noqa: E712
        )
        .order_by(EpisodeModel.season_number, EpisodeModel.episode_number)
    ).all()

    eps_by_series: dict[int, list[EpisodeModel]] = {}
    for ep in all_main_eps:
        if ep.series_id is not None:
            eps_by_series.setdefault(ep.series_id, []).append(ep)

    results: list[UpNextSeries] = []
    for sid in filtered_ids:
        eps = eps_by_series.get(sid, [])
        if not eps:
            continue
        watched_count = sum(1 for ep in eps if ep.id in watched_ep_by_id)
        if watched_count <= 0 or watched_count >= len(eps):
            continue
        next_ep = next(
            (ep for ep in eps if ep.id not in watched_ep_by_id and ep.file_path),
            None,
        )
        if next_ep is None or next_ep.id is None:
            continue
        results.append(
            UpNextSeries(
                series_id=sid,
                next_episode_id=next_ep.id,
                next_episode_code=f"S{next_ep.season_number:02d}E{next_ep.episode_number:02d}",
                next_episode_title=next_ep.title or "",
                watched_count=watched_count,
                total_count=len(eps),
                last_activity_at=latest_by_series[sid],
            )
        )

    results.sort(key=lambda item: item.last_activity_at, reverse=True)
    return results[:limit]


def get_watchlist_ids(session: Session, viewer_name: str, entity_type: str) -> set[int]:
    """Retourne les identifiants d'entités dans la liste « À voir » du spectateur."""
    rows = session.exec(
        select(ViewerStateModel.entity_id).where(
            ViewerStateModel.viewer_name == viewer_name,
            ViewerStateModel.entity_type == entity_type,
            ViewerStateModel.in_watchlist == True,  # noqa: E712
        )
    ).all()
    return set(rows)


def get_watched_ids(session: Session, viewer_name: str, entity_type: str) -> set[int]:
    """Retourne les identifiants vus pour un spectateur.

    Pour le profil par défaut, combine les lignes ``viewer_states`` et le champ
    historique ``MovieModel.watched`` / ``SeriesModel.watched`` (un enregistrement
    explicite ``watched=False`` dans ``viewer_states`` prévaut sur le champ legacy).
    """
    explicit_rows = session.exec(
        select(ViewerStateModel.entity_id, ViewerStateModel.watched).where(
            ViewerStateModel.viewer_name == viewer_name,
            ViewerStateModel.entity_type == entity_type,
        )
    ).all()
    explicit_map = {eid: bool(w) for eid, w in explicit_rows}
    watched = {eid for eid, w in explicit_map.items() if w}

    if _is_default_viewer(viewer_name):
        if entity_type == "movie":
            legacy_ids = session.exec(
                select(MovieModel.id).where(MovieModel.watched == True)  # noqa: E712
            ).all()
            for mid in legacy_ids:
                if mid is not None and explicit_map.get(mid, True):
                    watched.add(mid)
        elif entity_type == "series":
            legacy_ids = session.exec(
                select(SeriesModel.id).where(SeriesModel.watched == True)  # noqa: E712
            ).all()
            for sid in legacy_ids:
                if sid is not None and explicit_map.get(sid, True):
                    watched.add(sid)

    return watched
