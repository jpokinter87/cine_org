"""
Saisons dont un épisode est livré en plusieurs parties.

Certaines releases coupent un pilote ou un final double : la saison compte
plus de fichiers que TVDB n'a d'épisodes et tous les numéros suivants sont
décalés. Les durées officielles permettent de retrouver les parties à réunir.

Ce module se contente de *proposer* : la fusion attend le clic de l'utilisateur
(voir services/split_merger.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from src.adapters.file_system import IGNORED_PATTERNS
from src.core.entities.video import PendingValidation
from src.services.split_merger import MediaProbe, MergeError, common_tracks, probe_media
from src.utils.constants import VIDEO_EXTENSIONS
from src.utils.helpers import filename_title, normalize_accents

MAX_PARTS = 3
# Écart admis avec la durée officielle, arrondie au créneau par TVDB
TOLERANCE_RATIO = 0.12
TOLERANCE_MIN_MINUTES = 4.0
# Épisodes très courts : l'écart minimal ne dépasse pas cette part de la durée
TOLERANCE_MAX_RATIO = 0.25


@dataclass(frozen=True)
class SplitSource:
    """Un fichier de la saison, avec son numéro d'origine."""

    pending: PendingValidation
    path: Path
    episode: int
    minutes: float


@dataclass(frozen=True)
class SplitTarget:
    """Un épisode officiel et les fichiers qui le composent."""

    episode: int
    title: str
    runtime: int
    sources: tuple[SplitSource, ...]

    @property
    def minutes(self) -> float:
        """Durée totale des fichiers réunis."""
        return sum(s.minutes for s in self.sources)

    @property
    def is_merge(self) -> bool:
        """Vrai si l'épisode réunit plusieurs fichiers."""
        return len(self.sources) > 1


@dataclass
class SplitProposal:
    """
    Redécoupage proposé pour une saison, ou raison de l'absence de proposition.

    ``reason`` est vide quand la fusion est possible.
    """

    targets: list[SplitTarget] = field(default_factory=list)
    dropped_tracks: list[str] = field(default_factory=list)
    reason: str = ""

    @property
    def merges(self) -> list[SplitTarget]:
        """Épisodes à fusionner."""
        return [t for t in self.targets if t.is_merge]


def _within_tolerance(actual: float, official: float) -> bool:
    minimum = min(TOLERANCE_MIN_MINUTES, TOLERANCE_MAX_RATIO * official)
    allowed = max(minimum, TOLERANCE_RATIO * official)
    return abs(actual - official) <= allowed


def solve_split(
    durations: list[float], runtimes: list[float], limit: int = 2
) -> list[tuple[int, ...]]:
    """
    Cherche les tailles de groupes consécutifs redonnant les durées officielles.

    Args:
        durations: Durées des fichiers, dans l'ordre (minutes).
        runtimes: Durées officielles des épisodes (minutes).
        limit: Nombre de solutions au-delà duquel la recherche s'arrête.

    Returns:
        Les solutions, chacune donnant le nombre de fichiers par épisode.
    """
    solutions: list[tuple[int, ...]] = []
    # (fichier, épisode) déjà explorés sans solution : sans cette mémoire, le
    # nombre de chemins explose sur une longue saison d'épisodes courts.
    dead: set[tuple[int, int]] = set()

    def _search(start: int, sizes: tuple[int, ...]) -> None:
        if len(solutions) >= limit:
            return
        files_left = len(durations) - start
        episodes_left = len(runtimes) - len(sizes)
        if episodes_left == 0:
            if files_left == 0:
                solutions.append(sizes)
            return
        if not episodes_left <= files_left <= episodes_left * MAX_PARTS:
            return
        state = (start, len(sizes))
        if state in dead:
            return
        found_before = len(solutions)
        for size in range(1, MAX_PARTS + 1):
            group = durations[start : start + size]
            if len(group) == size and _within_tolerance(
                sum(group), runtimes[len(sizes)]
            ):
                _search(start + size, (*sizes, size))
        if len(solutions) == found_before:
            dead.add(state)

    _search(0, ())
    return solutions


def _is_unstored(path: Path) -> bool:
    try:
        return path.stat().st_nlink < 2
    except OSError:
        return False


def _series_title(path: Path) -> str:
    """Titre de série lu dans un nom de fichier, réduit pour la comparaison."""
    return normalize_accents(filename_title(path.name)).lower().strip()


def _outside_season_files(
    directory: Path,
    season: int,
    known: set[Path],
    parse: Callable[[str], tuple[Optional[int], Optional[int]]],
) -> list[Path]:
    """
    Vidéos de la même saison présentes dans le dossier mais absentes de la file.

    Dans un dossier commun à plusieurs séries, celles d'un autre titre ne
    comptent pas, ni les extraits et bonus que le scan ignore.
    """
    titles = {_series_title(p) for p in known}
    try:
        candidates = [
            p
            for p in directory.iterdir()
            if p.suffix.lower() in VIDEO_EXTENSIONS
            and p not in known
            and not any(word in p.name.lower() for word in IGNORED_PATTERNS)
        ]
    except OSError:
        return []
    return [
        p
        for p in candidates
        if parse(p.name)[0] == season and _series_title(p) in titles | {""}
    ]


def propose_split(
    season: int,
    files: list[tuple[int, PendingValidation]],
    episodes: list,
    parse: Callable[[str], tuple[Optional[int], Optional[int]]],
    probe: Callable[[Path], MediaProbe] = probe_media,
) -> SplitProposal:
    """
    Propose les fusions qui ramènent une saison au découpage officiel.

    Args:
        season: Numéro de saison.
        files: (numéro d'épisode lu, entrée de la file) de toute la saison.
        episodes: EpisodeDetails officiels de la saison.
        parse: Lecture (saison, épisode) d'un nom de fichier.
        probe: Lecture des pistes d'un fichier.

    Returns:
        La proposition ; ``reason`` explique un refus.
    """
    if season == 0:
        return SplitProposal(reason="les épisodes spéciaux ne sont pas redécoupés")
    sources = [
        SplitSource(
            pending=pending,
            path=Path(pending.video_file.path),
            episode=episode,
            minutes=(
                (pending.video_file.media_info.duration_seconds or 0) / 60
                if pending.video_file.media_info
                else 0.0
            ),
        )
        for episode, pending in sorted(files, key=lambda item: item[0])
    ]
    folders = {s.path.parent for s in sources}
    if len(folders) != 1:
        return SplitProposal(reason="les fichiers sont dans plusieurs dossiers")

    known = {s.path for s in sources}
    outside = _outside_season_files(folders.pop(), season, known, parse)
    if any(not _is_unstored(p) for p in outside):
        return SplitProposal(reason="une partie de la saison est déjà rangée")
    if outside:
        return SplitProposal(
            reason="un fichier de la saison n'est pas dans la file : "
            + ", ".join(sorted(p.name for p in outside))
        )
    if [s.episode for s in sources] != list(range(1, len(sources) + 1)):
        return SplitProposal(reason="la numérotation a un trou ou un doublon")
    if any(s.minutes <= 0 for s in sources):
        return SplitProposal(reason="la durée d'un fichier est inconnue")

    official = sorted(episodes, key=lambda e: e.episode_number)
    if [e.episode_number for e in official] != list(range(1, len(official) + 1)):
        return SplitProposal(reason="la numérotation TVDB de la saison a un trou")
    if not official or any(not getattr(e, "runtime", None) for e in official):
        return SplitProposal(reason="TVDB ne donne pas toutes les durées officielles")

    solutions = solve_split([s.minutes for s in sources], [e.runtime for e in official])
    if not solutions:
        return SplitProposal(
            reason="aucun regroupement ne redonne les durées officielles"
        )
    if len(solutions) > 1:
        return SplitProposal(reason="plusieurs regroupements sont possibles")

    targets: list[SplitTarget] = []
    start = 0
    for episode, size in zip(official, solutions[0], strict=True):
        targets.append(
            SplitTarget(
                episode=episode.episode_number,
                title=episode.title or "",
                runtime=int(episode.runtime),
                sources=tuple(sources[start : start + size]),
            )
        )
        start += size

    proposal = SplitProposal(targets=targets)
    for target in proposal.merges:
        try:
            _, dropped = common_tracks([probe(s.path) for s in target.sources])
        except MergeError as exc:
            return SplitProposal(reason=str(exc))
        proposal.dropped_tracks.extend(dropped)
    return proposal
