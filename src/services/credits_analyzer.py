"""
Vérification des candidats par le générique.

Lit le texte du générique (ffmpeg + Tesseract), y cherche les noms du casting
de chaque candidat et recommande celui que le générique désigne sans ambiguïté.
Le service ne valide rien : il fournit une recommandation et ses preuves.
"""

import asyncio
import re
import shutil
import subprocess
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from guessit import guessit
from loguru import logger
from rapidfuzz import fuzz

from src.core.ports.api_clients import SearchResult
from src.utils.constants import VIDEO_EXTENSIONS
from src.utils.helpers import normalize_accents

# Règle de décision : noms propres au candidat, et avance sur chaque rival.
MIN_EXCLUSIVE_NAMES = 2
MIN_LEAD = 2
MAX_CANDIDATES = 10

# Reconnaissance d'un nom dans le texte lu.
_MIN_NAME_LENGTH = 6
_MIN_SIMILARITY = 88

# Preuve forte : assez de noms pour conclure sans lire les autres zones.
_STRONG_MIN_NAMES = 4
_STRONG_SHARE = 0.5

# Zones lues : (de, à, intervalle entre deux images), en secondes depuis le bord.
# « before_end » couvre les longs génériques de films, où le casting défile bien
# avant les dernières minutes.
_ZONES = {
    "end": (5, 300, 6),
    "before_end": (300, 720, 8),
    "start": (5, 300, 6),
}
_MOVIE_ZONES = ("end", "before_end", "start")
_SERIES_ZONES = ("end", "start")
_MAX_FFMPEG = 4
_MAX_TESSERACT = 8
_FILE_TIMEOUT = 90.0
_LANGUAGES = ("fra", "eng")

_MAX_SIBLINGS = 2
_SEASON_RE = re.compile(r"[Ss](\d{1,2})[Ee]\d{1,3}")

# (source, id) -> noms du casting
FetchNames = Callable[[str, str], Awaitable[Sequence[str]]]


@dataclass(frozen=True)
class CreditsCandidate:
    """Un candidat et les noms de son casting (vide si indisponible)."""

    result: SearchResult
    names: tuple[str, ...] = ()


@dataclass(frozen=True)
class CandidateEvidence:
    """Noms d'un candidat retrouvés dans le générique."""

    candidate: CreditsCandidate
    found: tuple[str, ...] = ()
    exclusive: tuple[str, ...] = ()  # absents du casting des autres candidats


@dataclass
class CreditsVerdict:
    """Résultat : un candidat recommandé, ou le motif de l'absence de conclusion."""

    evidences: list[CandidateEvidence] = field(default_factory=list)
    recommended: Optional[CandidateEvidence] = None
    reason: str = ""
    files_read: int = 0

    @property
    def without_cast(self) -> list[CreditsCandidate]:
        """Candidats dont le casting n'a pas pu être comparé."""
        return [e.candidate for e in self.evidences if not e.candidate.names]

    @property
    def is_strong(self) -> bool:
        """
        Vrai si la recommandation peut se passer d'une lecture complète.

        Quelques noms ne suffisent pas : un remake peut saluer les acteurs de
        l'original dans ses dernières minutes.
        """
        if self.recommended is None:
            return False
        expected = len(self.recommended.candidate.names) * _STRONG_SHARE
        return len(self.recommended.exclusive) >= max(_STRONG_MIN_NAMES, expected)

    def withhold(self, reason: str) -> None:
        """Retire la recommandation en gardant les preuves."""
        self.recommended = None
        self.reason = reason


def _normalize(text: str) -> str:
    """Minuscules, sans accents ni ponctuation."""
    return re.sub(r"[^a-z0-9]+", " ", normalize_accents(text).lower()).strip()


def _in_line(name: str, line: str) -> bool:
    """
    Vrai si le nom complet figure dans la ligne (textes normalisés).

    La comparaison se fait sur des mots entiers : « Ann Lee » n'est pas dans
    « Joann Leeds ». Un mot de plus ou de moins couvre les espaces mal lus.
    """
    if fuzz.partial_ratio(name, line) < _MIN_SIMILARITY:
        return False
    words, size = line.split(), len(name.split())
    return any(
        fuzz.ratio(name, " ".join(words[i : i + n])) >= _MIN_SIMILARITY
        for n in range(1, size + 2)
        for i in range(len(words) - n + 1)
    )


def find_names(names: Iterable[str], lines: Iterable[str]) -> tuple[str, ...]:
    """
    Noms retrouvés dans les lignes lues.

    Seuls les noms d'au moins deux mots et six caractères sont cherchés.
    """
    texts = {_normalize(line) for line in lines}
    found = []
    for name in names:
        wanted = _normalize(name)
        if len(wanted) < _MIN_NAME_LENGTH or " " not in wanted:
            continue
        if any(_in_line(wanted, text) for text in texts):
            found.append(name)
    return tuple(found)


def _is_shared(name: str, others: Iterable[str]) -> bool:
    """Vrai si un autre casting contient ce nom, ou un nom qu'on confondrait."""
    wanted = _normalize(name)
    return any(
        _in_line(wanted, other) or _in_line(other, wanted)
        for other in map(_normalize, others)
        if other
    )


def decide(
    candidates: Sequence[CreditsCandidate], lines: Sequence[str]
) -> CreditsVerdict:
    """
    Applique la règle de décision au texte lu.

    Un candidat est recommandé s'il a au moins deux noms propres dans le
    générique et au moins deux de plus que chaque rival. L'absence de noms
    n'élimine jamais un candidat, et un rival sans casting connu mais aussi bien
    noté empêche de conclure : il pourrait partager ces noms.
    """
    evidences = []
    for candidate in candidates:
        found = find_names(candidate.names, lines)
        others = [n for c in candidates if c is not candidate for n in c.names]
        exclusive = tuple(n for n in found if not _is_shared(n, others))
        evidences.append(CandidateEvidence(candidate, found, exclusive))
    evidences.sort(key=lambda e: len(e.exclusive), reverse=True)

    verdict = CreditsVerdict(evidences=evidences)
    if not any(c.names for c in candidates):
        verdict.reason = "casting indisponible pour tous les candidats"
        return verdict
    if not any(_normalize(line) for line in lines):
        verdict.reason = "aucun texte lisible dans le générique"
        return verdict

    best = len(evidences[0].exclusive)
    second = len(evidences[1].exclusive) if len(evidences) > 1 else 0
    if best >= MIN_EXCLUSIVE_NAMES and best - second >= MIN_LEAD:
        verdict.recommended = evidences[0]
        score = evidences[0].candidate.result.score
        if any(c.result.score >= score for c in verdict.without_cast):
            verdict.withhold("casting indisponible pour un candidat aussi bien noté")
    elif not any(e.found for e in evidences):
        verdict.reason = "aucun nom des castings retrouvé dans le générique"
    elif second or best >= MIN_EXCLUSIVE_NAMES:
        verdict.reason = "le générique ne départage pas les candidats"
    elif best:
        verdict.reason = "un seul nom retrouvé, ce n'est pas assez pour conclure"
    else:
        verdict.reason = "les noms retrouvés sont communs à plusieurs candidats"
    return verdict


def missing_prerequisites() -> str:
    """Ce qui manque pour lire un générique, avec la marche à suivre (vide si rien)."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        return "ffmpeg est absent (sudo apt install ffmpeg)"
    install = "sudo apt install tesseract-ocr tesseract-ocr-fra"
    if not shutil.which("tesseract"):
        return f"Tesseract est absent ({install})"
    listing = subprocess.run(
        ["tesseract", "--list-langs"], capture_output=True, text=True, timeout=10
    )
    installed = (listing.stdout + listing.stderr).split()
    missing = [lang for lang in _LANGUAGES if lang not in installed]
    if missing:
        return f"langue Tesseract absente : {', '.join(missing)} ({install})"
    return ""


async def _run(*command: str, stdin: Optional[bytes] = None) -> bytes:
    """
    Exécute une commande en priorité basse et rend sa sortie (vide si échec).

    Le processus est tué si l'appel est interrompu (échéance, annulation).
    """
    process = await asyncio.create_subprocess_exec(
        "nice",
        "-n",
        "10",
        *command,
        stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await process.communicate(stdin)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return output if process.returncode == 0 else b""


class CreditsReader:
    """Lit le texte affiché dans une zone d'une vidéo (voir ``_ZONES``)."""

    def __init__(self) -> None:
        self._ffmpeg = asyncio.Semaphore(_MAX_FFMPEG)
        self._tesseract = asyncio.Semaphore(_MAX_TESSERACT)

    async def read(self, path: Path, zone: str, lines: list[str]) -> None:
        """
        Ajoute à ``lines`` le texte de la zone, au fil de la lecture.

        La vidéo n'est que lue ; les images passent en mémoire, sans fichier
        temporaire. En cas d'interruption, les lignes déjà lues restent acquises.
        """
        output = await _run(
            *("ffprobe", "-v", "error", "-show_entries", "format=duration"),
            *("-of", "csv=p=0", str(path)),
        )
        try:
            duration = float(output)
        except ValueError:
            logger.warning(f"Durée illisible, générique non lu : {path.name}")
            return

        offsets = range(*_ZONES[zone])
        if zone == "start":
            # Sans relire ce que la fin couvre déjà sur une vidéo courte
            times = [float(o) for o in offsets if o < duration - _ZONES["end"][1]]
        else:
            times = [duration - o for o in offsets if duration - o > 0]

        async with asyncio.TaskGroup() as group:
            for time in times:
                group.create_task(self._read_frame(path, time, lines))

    async def _read_frame(self, path: Path, time: float, lines: list[str]) -> None:
        async with self._ffmpeg:
            image = await _run(
                *("ffmpeg", "-v", "error", "-ss", f"{time:.2f}", "-i", str(path)),
                *("-frames:v", "1", "-vf", "scale='min(1920,iw)':-2,format=gray"),
                *("-f", "image2pipe", "-c:v", "png", "-"),
            )
        if not image:
            return
        async with self._tesseract:
            text = await _run(
                *("env", "OMP_THREAD_LIMIT=1", "tesseract", "stdin", "stdout"),
                *("-l", "+".join(_LANGUAGES), "--psm", "11"),
                stdin=image,
            )
        lines.extend(text.decode("utf-8", errors="replace").splitlines())


def _episode_key(filename: str) -> Optional[tuple]:
    """(titre, année, saison) d'un épisode, None si ce n'en est pas un."""
    match = _SEASON_RE.search(filename)
    if not match:
        return None
    info = guessit(filename)
    title = str(info.get("title", "")).lower().strip()
    return (title, info.get("year"), int(match.group(1))) if title else None


def sibling_episodes(path: Path) -> list[Path]:
    """
    Autres épisodes de la même saison, dans le même dossier (deux au plus).

    Le titre et l'année du nom de fichier doivent aussi correspondre : un
    dossier peut mêler plusieurs séries, y compris homonymes.
    """
    key = _episode_key(path.name)
    if key is None:
        return []
    siblings: list[Path] = []
    for other in sorted(path.parent.iterdir()):
        if (
            other.name != path.name
            and other.suffix.lower() in VIDEO_EXTENSIONS
            and _episode_key(other.name) == key
        ):
            siblings.append(other)
            if len(siblings) == _MAX_SIBLINGS:
                break
    return siblings


async def _load_candidate(
    result: SearchResult, fetch_names: FetchNames
) -> CreditsCandidate:
    """Candidat avec son casting ; une API en panne donne un casting vide."""
    try:
        names = tuple(await fetch_names(result.source, result.id))
    except Exception as e:
        logger.warning(f"Casting indisponible pour {result.title} ({result.id}) : {e}")
        names = ()
    return CreditsCandidate(result, names)


async def verify_by_credits(
    path: Path,
    results: Sequence[SearchResult],
    fetch_names: FetchNames,
    *,
    is_series: bool = False,
    reader: Optional[CreditsReader] = None,
    timeout: float = _FILE_TIMEOUT,
) -> CreditsVerdict:
    """
    Cherche quel candidat le générique d'un fichier désigne.

    Lit la fin, puis les zones suivantes tant que la preuve n'est pas forte,
    puis au plus deux autres épisodes de la saison pour une série. Une preuve
    faible n'est retenue qu'après la lecture complète d'un fichier.

    Args:
        path: Fichier vidéo à identifier
        results: Candidats ; les dix mieux notés sont comparés
        fetch_names: Fournit le casting d'un candidat (source, id)
        is_series: Autorise le cumul avec les épisodes voisins
        reader: Lecteur de générique (remplaçable en test)
        timeout: Durée maximale de lecture par fichier, en secondes

    Returns:
        CreditsVerdict : recommandation et preuves, ou motif
    """
    best = sorted(results, key=lambda r: r.score, reverse=True)[:MAX_CANDIDATES]
    candidates = await asyncio.gather(*(_load_candidate(r, fetch_names) for r in best))

    lines: list[str] = []
    verdict = decide(candidates, lines)
    if not any(c.names for c in candidates):
        return verdict

    reader = reader or CreditsReader()
    files = [path]
    if is_series:
        files += await asyncio.to_thread(sibling_episodes, path)

    for count, file in enumerate(files, start=1):
        try:
            async with asyncio.timeout(timeout):
                for zone in _SERIES_ZONES if is_series else _MOVIE_ZONES:
                    await reader.read(file, zone, lines)
                    verdict = decide(candidates, lines)
                    if verdict.is_strong:
                        break
        except TimeoutError:
            logger.warning(f"Lecture du générique interrompue : {file.name}")
            verdict = decide(candidates, lines)
            if verdict.recommended and not verdict.is_strong:
                verdict.withhold("lecture interrompue avant une preuve suffisante")
        verdict.files_read = count
        if verdict.recommended:
            break
    return verdict
