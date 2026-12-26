"""
Detection d'anomalies de decoupage de saisons a l'issue du workflow.

Regroupe les fichiers en attente qui ont un numero d'episode superieur
au nombre d'episodes canonique declare par TVDB, afin de proposer a
l'utilisateur une resolution groupee (acceptation comme decoupage
alternatif, ignorance ponctuelle, ou mise a la corbeille).

Utilise en fin de ``_run_web_workflow`` pour peupler
``WorkflowProgress.anomaly_groups`` consomme par le template
``workflow/_results.html``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any, Optional

from loguru import logger
from sqlmodel import Session, select

from src.core.entities.video import PendingValidation, ValidationStatus
from src.infrastructure.persistence.models import EpisodeModel, SeriesModel
from src.services.episode_remap import find_remap
from src.services.season_split import SplitProposal, propose_split
from src.utils.helpers import parse_candidates


TITLE_SIMILARITY_THRESHOLD = 0.7


@dataclass
class ExcessEpisodeGroup:
    """
    Groupe de pendings (tvdb_id, season) avec episodes au-dela du canon.

    Attributs:
        tvdb_id: ID TVDB du candidat top pour tous les pendings du groupe.
        series_title: Titre localise depuis le candidat TVDB.
        series_year: Annee depuis le candidat TVDB (optionnelle).
        season_number: Numero de saison concerne.
        tvdb_count: Nombre d'episodes officiels TVDB pour la saison.
        pendings: Pendings du groupe dont episode_number > tvdb_count,
            tries par episode_number croissant.
        validated_seasons_count: Nombre de saisons distinctes deja
            presentes en DB pour cette serie (signal de confiance).
        season_pendings: Tous les fichiers de la saison presents dans la file.
        split: Fusion proposee, ou raison de son absence.
    """

    tvdb_id: int
    series_title: str
    series_year: Optional[int]
    season_number: int
    tvdb_count: int
    pendings: list[PendingValidation] = field(default_factory=list)
    validated_seasons_count: int = 0
    season_pendings: list[PendingValidation] = field(default_factory=list)
    split: SplitProposal = field(default_factory=SplitProposal)

    @property
    def season_pending_ids(self) -> set[str]:
        """Ids de tous les fichiers de la saison, excedentaires ou non."""
        return {p.id for p in [*self.season_pendings, *self.pendings] if p.id}

    @property
    def can_merge(self) -> bool:
        """Vrai si une fusion est proposee pour cette saison."""
        return bool(self.split.merges) and not self.split.reason

    @property
    def summary(self) -> str:
        """Libelle court : serie, saison, nombre de fichiers et suite a donner."""
        year = f" ({self.series_year})" if self.series_year else ""
        action = (
            "fusion proposée dans l'écran Import"
            if self.can_merge
            else self.split.reason or "à traiter dans l'écran Import"
        )
        return (
            f"{self.series_title}{year} saison {self.season_number}, "
            f"{len(self.season_pendings)} fichier(s) pour {self.tvdb_count} "
            f"épisode(s) — {action}"
        )

    @property
    def episode_numbers(self) -> list[int]:
        """Numeros d'episode excedentaires, par ordre croissant."""
        nums: list[int] = []
        for p in self.pendings:
            _, ep = _parse_season_episode(p)
            if ep is not None:
                nums.append(ep)
        return sorted(nums)

    @property
    def max_episode_number(self) -> int:
        """Valeur max des episode_number du groupe."""
        nums = self.episode_numbers
        return max(nums) if nums else self.tvdb_count


@dataclass
class ExcessSeasons:
    """Fichiers a exclure de la validation automatique, et libelles associes."""

    pending_ids: set[str] = field(default_factory=set)
    labels: list[str] = field(default_factory=list)


class AnomalyDetector:
    """
    Detecte les groupes (serie, saison) dont des episodes depassent le canon.

    Le detecteur regroupe les fichiers en attente (PENDING) par top
    candidat TVDB et numero de saison, puis ne conserve que les groupes
    contenant au moins un episode au-dela du nombre declare par TVDB.
    """

    def __init__(self, session: Session, tvdb_client, pending_repo) -> None:
        self._session = session
        self._tvdb_client = tvdb_client
        self._pending_repo = pending_repo

    async def find_excess_episode_groups(
        self,
        pendings: Optional[list[PendingValidation]] = None,
        validated: Optional[list[PendingValidation]] = None,
    ) -> list[ExcessEpisodeGroup]:
        """
        Retourne les groupes d'anomalies detectes.

        Args:
            pendings: Fichiers en attente (par defaut ceux du repository).
            validated: Fichiers deja valides, pour completer les saisons.

        Pipeline :
        1. Parcourir les pendings en statut PENDING.
        2. Parser chaque filename (title, year, season, episode) via guessit.
        3. Grouper par (title_lower, year, season).
        4. Pour chaque groupe, refaire une recherche TVDB sur title+year
           (independante du filtrage du pipeline de matching qui a pu
           eliminer le bon candidat parce que episode > canon).
        5. Retenir le resultat TVDB dont le titre a la similarite la plus
           elevee (seuil `TITLE_SIMILARITY_THRESHOLD`).
        6. Appeler `get_season_episode_count(tvdb_id, season)`.
        7. Filtrer : ne garder que les pendings avec episode > count.
        8. Compter les saisons validees de la serie (DB).
        """
        if self._tvdb_client is None:
            return []

        if pendings is None:
            pendings = self._pending_repo.list_pending()
        pendings = [
            p for p in pendings if p.validation_status == ValidationStatus.PENDING
        ]
        # Une saison validée à la main reste contrôlée : sinon, valider puis
        # rescanner lèverait le blocage du rangement.
        queue = {p.id or id(p): p for p in [*(validated or []), *pendings]}
        if not queue:
            return []

        from src.adapters.parsing.guessit_parser import GuessitFilenameParser
        from src.core.value_objects.parsed_info import MediaType

        parser = GuessitFilenameParser()

        # Groupe par (title parsed, year parsed, season)
        groups: dict[
            tuple[str, Optional[int], int], list[tuple[int, PendingValidation]]
        ] = {}
        for pending in queue.values():
            if not pending.video_file or not pending.video_file.filename:
                continue
            filename = pending.video_file.filename
            parsed = parser.parse(filename, MediaType.SERIES)
            if (
                not parsed.title
                or parsed.season is None
                or parsed.episode is None
            ):
                continue
            # Saison deja redecoupee : son numero est confirme
            if find_remap(self._session, pending.video_file.path):
                continue
            key = (parsed.title.lower(), parsed.year, parsed.season)
            groups.setdefault(key, []).append((parsed.episode, pending))

        if not groups:
            return []

        search_cache: dict[tuple[str, Optional[int]], list] = {}
        result_groups: list[ExcessEpisodeGroup] = []

        for (title_lower, year, season), items in groups.items():
            cache_key = (title_lower, year)
            if cache_key not in search_cache:
                try:
                    search_cache[cache_key] = await self._tvdb_client.search(
                        title_lower, year=year
                    )
                except Exception as exc:
                    logger.debug(
                        "TVDB search echec pour %s (%s): %s",
                        title_lower,
                        year,
                        exc,
                    )
                    search_cache[cache_key] = []

            results = search_cache[cache_key] or []
            if not results:
                continue

            # Selectionner le resultat TVDB dont le titre est le plus
            # proche du titre parse. Evite les faux positifs type
            # "The Big Bake" quand on cherche "The Big C".
            ratios = {
                str(r.id): max(
                    _title_similarity(getattr(r, name, None) or "", title_lower)
                    for name in ("title", "original_title")
                )
                for r in results
            }
            best_ratio = max(ratios.values())
            if best_ratio < TITLE_SIMILARITY_THRESHOLD:
                continue
            homonyms = [r for r in results if ratios[str(r.id)] >= best_ratio - 0.01]
            # Séries homonymes : celle que l'utilisateur a déjà retenue, sinon la
            # première proposée par TVDB
            chosen = {
                p.selected_candidate_id
                for _, p in items
                if p.validation_status == ValidationStatus.VALIDATED
            }
            best = next((r for r in homonyms if str(r.id) in chosen), homonyms[0])

            try:
                tvdb_id = int(best.id)
            except (TypeError, ValueError):
                continue

            try:
                canonical_count = await self._tvdb_client.get_season_episode_count(
                    str(tvdb_id), season
                )
            except Exception as exc:
                logger.debug(
                    "TVDB count echec pour (%s, S%02d): %s",
                    tvdb_id,
                    season,
                    exc,
                )
                continue

            if canonical_count is None:
                continue

            items = [i for i in items if _belongs_to(i[1], tvdb_id, title_lower)]

            # Decoupage alternatif deja accepte pour cette saison
            allowed = max(canonical_count, self._override_count(tvdb_id, season))
            excess = [
                pending
                for ep, pending in items
                if ep > allowed
            ]
            if not excess:
                continue

            excess.sort(key=lambda p: (_parse_season_episode(p)[1] or 0))

            split = await self._propose_split(
                tvdb_id, season, items, ambiguous=len(homonyms) > 1
            )

            result_groups.append(
                ExcessEpisodeGroup(
                    tvdb_id=tvdb_id,
                    series_title=str(
                        getattr(best, "title", None) or title_lower
                    ),
                    series_year=_safe_int(getattr(best, "year", None)),
                    season_number=season,
                    tvdb_count=canonical_count,
                    pendings=excess,
                    validated_seasons_count=self._count_validated_seasons(tvdb_id),
                    season_pendings=[p for _, p in sorted(items, key=lambda i: i[0])],
                    split=split,
                )
            )

        result_groups.sort(key=lambda g: (g.series_title.lower(), g.season_number))
        return result_groups

    async def _propose_split(
        self,
        tvdb_id: int,
        season: int,
        items: list[tuple[int, PendingValidation]],
        ambiguous: bool,
    ) -> SplitProposal:
        """Fusion proposee pour la saison ; une erreur donne une raison, jamais un echec."""
        if ambiguous:
            return SplitProposal(reason="plusieurs séries portent ce titre")
        try:
            episodes = [
                e
                for e in await self._tvdb_client.get_all_episodes(str(tvdb_id))
                if e.season_number == season
            ]
            return await asyncio.to_thread(
                propose_split, season, items, episodes, _parse_name
            )
        except Exception as exc:
            logger.warning(
                "Recherche de fusion échouée ({} S{:02d}) : {}", tvdb_id, season, exc
            )
            return SplitProposal(reason="l'analyse des fichiers a échoué")

    def _override_count(self, tvdb_id: int, season: int) -> int:
        """Nombre d'episodes du decoupage alternatif accepte, 0 sans."""
        from src.services.workflow.pending_factory import _lookup_override_count

        try:
            return _lookup_override_count(self._session, tvdb_id, season) or 0
        except Exception as exc:
            logger.debug("Override illisible ({}) : {}", tvdb_id, exc)
            return 0

    def _count_validated_seasons(self, tvdb_id: int) -> int:
        """Nombre de saisons distinctes deja en DB pour la serie."""
        try:
            rows = self._session.exec(
                select(EpisodeModel.season_number)
                .join(SeriesModel, SeriesModel.id == EpisodeModel.series_id)
                .where(SeriesModel.tvdb_id == tvdb_id)
            ).all()
        except Exception as exc:
            logger.debug("count_validated_seasons erreur (%s): %s", tvdb_id, exc)
            return 0
        return len({s for s in rows if s is not None})


def _parse_name(filename: str) -> tuple[Optional[int], Optional[int]]:
    """(saison, episode) lus dans un nom de fichier, sans valeur par defaut."""
    from src.adapters.parsing.guessit_parser import GuessitFilenameParser
    from src.core.value_objects.parsed_info import MediaType

    parsed = GuessitFilenameParser().parse(filename, MediaType.SERIES)
    return parsed.season, parsed.episode


def _belongs_to(pending: PendingValidation, tvdb_id: int, title_lower: str) -> bool:
    """
    Faux si l'utilisateur a rattaché ce fichier à une autre série que celle
    contrôlée : son choix prime sur la lecture du nom de fichier.
    """
    if (
        pending.validation_status != ValidationStatus.VALIDATED
        or not pending.selected_candidate_id
    ):
        return True
    selected = next(
        (
            c
            for c in parse_candidates(pending.candidates)
            if c.id == pending.selected_candidate_id
        ),
        None,
    )
    if selected is None or selected.source == "tvdb":
        return str(pending.selected_candidate_id) == str(tvdb_id)
    return _title_similarity(selected.title, title_lower) >= TITLE_SIMILARITY_THRESHOLD


def _title_similarity(candidate_title: str, target_lower: str) -> float:
    """Ratio de similarite SequenceMatcher, insensible a la casse."""
    if not candidate_title:
        return 0.0
    return SequenceMatcher(None, candidate_title.lower(), target_lower).ratio()


def _top_tvdb_candidate(candidates: list) -> Optional[dict]:
    """Retourne le candidat TVDB au score le plus eleve (dict ou None)."""
    best: Optional[dict] = None
    best_score = -1.0
    for cand in candidates or []:
        if isinstance(cand, dict):
            source = cand.get("source", "")
            score = float(cand.get("score", 0) or 0)
            as_dict = cand
        else:
            source = getattr(cand, "source", "")
            score = float(getattr(cand, "score", 0) or 0)
            as_dict = {
                "id": getattr(cand, "id", None),
                "title": getattr(cand, "title", None),
                "year": getattr(cand, "year", None),
                "score": score,
                "source": source,
            }
        if source != "tvdb":
            continue
        if score > best_score:
            best = as_dict
            best_score = score
    return best


def _parse_season_episode(
    pending: PendingValidation,
) -> tuple[Optional[int], Optional[int]]:
    """Extrait (season, episode) du nom de fichier via guessit."""
    if not pending.video_file or not pending.video_file.filename:
        return None, None
    return _parse_name(pending.video_file.filename)


def _safe_int(value: Any) -> Optional[int]:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
