"""
Vérification des candidats par le générique.

Lit le texte du générique (ffmpeg + Tesseract), y cherche l'année du copyright
(films) puis les noms du casting de chaque candidat, et recommande celui que le
générique désigne sans ambiguïté.
Le service ne valide rien : il fournit une recommandation et ses preuves.
"""

import asyncio
import contextlib
import re
import shutil
import subprocess
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional

from guessit import guessit
from loguru import logger
from rapidfuzz import fuzz

from src.core.ports.api_clients import SearchResult
from src.services.matcher import MatcherService, calculate_series_score
from src.services.split_merger import media_url
from src.utils.constants import VIDEO_EXTENSIONS
from src.utils.helpers import filename_title, normalize_accents

# Règle de décision : noms propres au candidat, et avance sur chaque rival.
MIN_EXCLUSIVE_NAMES = 2
MIN_LEAD = 2
MAX_CANDIDATES = 10

# Reconnaissance d'un nom dans le texte lu.
_MIN_NAME_LENGTH = 6
_MIN_SIMILARITY = 88

# Année du copyright : tolérance entre production et sortie.
_YEAR_TOLERANCE = 1
_FIRST_YEAR = 1900
_COPYRIGHT_RE = re.compile(r"©|\(c\)|copyright", re.IGNORECASE)
_YEAR_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
# Forme canonique seulement : « MIMI » ou « MVM » sont des noms de sociétés.
_ROMAN_RE = re.compile(
    r"\b(?=[MDCLXVI]{3})M{1,2}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})\b"
)
# Copyright d'une réédition ou d'un doublage, pas du film (texte normalisé).
_REISSUE_RE = re.compile(
    r"\b(?:restor\w*|restaur\w*|remaster\w*|dubb\w*|doublage|synchron\w*"
    r"|subtit\w*|sous titr\w*)\b"
)
_ROMAN_VALUES = {"M": 1000, "D": 500, "C": 100, "L": 50, "X": 10, "V": 5, "I": 1}

# Sépare les lignes de deux images : la fin de l'une ne se lit pas avec l'autre.
FRAME_BREAK = "\f"

# Preuve forte : assez de noms pour conclure sans lire les autres zones.
_STRONG_MIN_NAMES = 4
_STRONG_SHARE = 0.5

# Zones lues : (de, à, intervalle entre deux images), en secondes depuis le bord.
# « before_end » couvre les longs génériques de films, où le casting défile bien
# avant les dernières minutes. « before_dubbing » se compte depuis le premier
# carton de doublage. « opening » n'est qu'une sonde : voir ``_opening_sequences``.
_ZONES = {
    "last_minute": (2, 62, 5),
    "end": (62, 300, 6),
    "before_dubbing": (1, 90, 2),
    "before_end": (300, 720, 8),
    "opening": (4, 720, 8),
}
_MOVIE_ZONES = ("last_minute", "opening", "end", "before_dubbing", "before_end")
_SERIES_ZONES = ("last_minute", "opening", "end", "before_dubbing")
_MAX_FFMPEG = 8
_MAX_TESSERACT = 16

# Image rendue lisible par Tesseract. Au début, les noms s'affichent sur l'image du
# film : on n'en garde que ce qui est plus clair que son entourage.
_SCALE = "scale='min(1920,iw)':-2,format=gray"
_TITLE_CARD = (
    f"{_SCALE},split[a][b];[b]boxblur=20:2[c];"
    "[a][c]blend=all_expr='clip((A-B)*4,0,255)',negate"
)

# Mentions qui signalent un générique de début (texte normalisé).
_OPENING_RE = re.compile(
    r"\b(?:(?:directed|written|produced|created|edited|music|casting|story"
    r"|teleplay|screenplay) by|based on|starring"
    r"|(?:executive|co) producers?|production designer|director of photography"
    r"|un film de|(?:realise|ecrit|cree|produit) par|realisation|scenario|musique"
    r"|producteurs?|directeur de la photographie)\b"
)
# Lecture fine autour d'une mention, en secondes : les vedettes la précèdent.
_OPENING_BEFORE = 64
_OPENING_AFTER = 24
_OPENING_MAX_FRAMES = 240
# Décoder une séquence d'un trait coûte bien moins que d'y sauter image par image.
_SEQUENCE_LENGTH = 20
_PNG = b"\x89PNG\r\n\x1a\n"

# Titres des cartons de doublage (texte normalisé), ajoutés après le vrai générique.
_DUBBING_RE = re.compile(
    r"\b(?:deutsche fassung|synchronstudio"
    r"|version francaise|studio de doublage|voix additionnelles"
    r"|version en (?:espanol|castellano)|estudio de doblaje|voces adicionales"
    r"|versione italiana|direzione del doppiaggio|voci aggiuntive"
    r"|versao brasileira|dublagem|vozes adicionais"
    r"|turkce versiyonu|seslendirenler|wersja polska)\b"
)
# Écart maximal entre deux cartons reconnus : les langues non latines sont illisibles.
_DUBBING_GAP = 45
_FILE_TIMEOUT = 90.0
# Part du temps laissée au générique de début, pour toujours lire aussi la fin.
_OPENING_SHARE = 0.6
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
    year: Optional[int] = None  # année de copyright la plus récente (films)
    by_year: bool = False  # l'année suffit à désigner le candidat
    # L'année peut être celle d'une réédition d'un candidat plus ancien
    unsure_year: bool = False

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
        if self.by_year and not self.unsure_year:
            return True
        expected = len(self.recommended.candidate.names) * _STRONG_SHARE
        return len(self.recommended.exclusive) >= max(_STRONG_MIN_NAMES, expected)

    def withhold(self, reason: str) -> None:
        """Retire la recommandation en gardant les preuves."""
        self.recommended = None
        self.by_year = False
        self.reason = reason


def _normalize(text: str) -> str:
    """Minuscules, sans accents ni ponctuation."""
    return re.sub(r"[^a-z0-9]+", " ", normalize_accents(text).lower()).strip()


def _is_searchable(name: str) -> bool:
    """Vrai si un nom normalisé est assez long pour être cherché dans le texte."""
    return len(name) >= _MIN_NAME_LENGTH and " " in name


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


def _with_following(
    lines: Iterable[str], clean: Callable[[str], str]
) -> list[tuple[str, str]]:
    """Lignes non vides, chacune avec la suivante de la même image (sinon vide)."""
    pairs: list[tuple[str, str]] = []
    joined = False
    for line in lines:
        if line == FRAME_BREAK:
            joined = False
            continue
        text = clean(line)
        if not text:
            continue
        if joined:
            pairs[-1] = (pairs[-1][0], text)
        pairs.append((text, ""))
        joined = True
    return pairs


def find_names(names: Iterable[str], lines: Iterable[str]) -> tuple[str, ...]:
    """
    Noms retrouvés dans les lignes lues.

    Seuls les noms d'au moins deux mots et six caractères sont cherchés.
    """
    entries = _with_following(lines, _normalize)
    # Prénom et nom sur deux lignes : elles doivent former le nom à elles seules
    pairs = {f"{first} {second}" for first, second in entries if second}
    texts = {text for text, _ in entries}
    found = []
    for name in names:
        wanted = _normalize(name)
        if not _is_searchable(wanted):
            continue
        if any(_in_line(wanted, text) for text in texts) or any(
            fuzz.ratio(wanted, pair) >= _MIN_SIMILARITY for pair in pairs
        ):
            found.append(name)
    return tuple(found)


def _is_shared(name: str, others: Iterable[str]) -> bool:
    """
    Vrai si un autre casting contient ce nom, ou un nom qu'on confondrait.

    Un nom jamais cherché (trop court, un seul mot) ne masque pas les autres :
    « Lee » ne rend pas « Christopher Lee » commun.
    """
    wanted = _normalize(name)
    return any(
        _in_line(wanted, other) or _in_line(other, wanted)
        for other in map(_normalize, others)
        if _is_searchable(other)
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


def _roman_to_int(text: str) -> int:
    values = [_ROMAN_VALUES[c] for c in text]
    return sum(
        -value if value < following else value
        for value, following in zip(values, [*values[1:], 0])
    )


def copyright_years(lines: Sequence[str]) -> list[int]:
    """
    Années lues à côté d'une mention de copyright (même ligne ou suivante).

    Les années en chiffres romains sont comprises (« MCMLXXVIII »). Le copyright
    d'une restauration ou d'un doublage ne compte pas.
    """
    years = []
    for text, following in _with_following(lines, str.strip):
        if not _COPYRIGHT_RE.search(text) or _REISSUE_RE.search(_normalize(text)):
            continue
        near = f"{text} {following}"
        years += [int(y) for y in _YEAR_RE.findall(near)]
        years += [_roman_to_int(y) for y in _ROMAN_RE.findall(near)]
    return [y for y in years if _FIRST_YEAR <= y <= date.today().year + 1]


def _candidate_of_year(
    candidates: Sequence[CreditsCandidate], year: int, title: str
) -> Optional[CreditsCandidate]:
    """
    Seul candidat sorti cette année-là, à un an près.

    None si l'année ne départage rien : candidat unique, plusieurs candidats
    possibles, ou titre trop éloigné de celui du fichier.
    """
    if len(candidates) < 2:
        return None
    matching = [
        c
        for c in candidates
        if c.result.year is None or abs(c.result.year - year) <= _YEAR_TOLERANCE
    ]
    if len(matching) != 1 or matching[0].result.year is None:
        return None
    result = matching[0].result
    similarity = calculate_series_score(title, result.title, result.original_title)
    return matching[0] if similarity >= MatcherService.MATCH_THRESHOLD else None


def decide_movie(
    candidates: Sequence[CreditsCandidate], lines: Sequence[str], title: str
) -> CreditsVerdict:
    """
    Règle des films : l'année du copyright, sinon le casting.

    Seule l'année la plus récente compte : chansons et archives affichent des
    copyrights plus anciens que le film. Si l'année et le casting désignent deux
    candidats différents, rien n'est recommandé.

    Une réédition peut afficher un copyright récent sans se nommer : si un rival
    plus ancien a un casting connu, l'année n'est une preuve forte qu'avec au
    moins un nom propre au candidat. Le casting est donc lu avant de conclure.
    """
    verdict = decide(candidates, lines)
    verdict.year = max(copyright_years(lines), default=None)
    if verdict.year is None:
        return verdict
    chosen = _candidate_of_year(candidates, verdict.year, title)
    if chosen is None:
        return verdict
    if verdict.recommended and verdict.recommended.candidate is not chosen:
        verdict.withhold("l'année et le casting lus au générique se contredisent")
        return verdict
    verdict.recommended = next(e for e in verdict.evidences if e.candidate is chosen)
    verdict.by_year = True
    verdict.unsure_year = not verdict.recommended.exclusive and any(
        c.names and c.result.year and c.result.year < chosen.result.year
        for c in candidates
        if c is not chosen
    )
    verdict.reason = ""
    return verdict


def dubbing_start(frames: Mapping[int, Sequence[str]]) -> Optional[int]:
    """
    Début des crédits de doublage, en secondes avant la fin (None si absents).

    Remonte de carton en carton depuis la fin, en passant ceux qui sont illisibles.

    Args:
        frames: Lignes lues, par distance à la fin de la vidéo en secondes
    """
    start = None
    for offset in sorted(frames):
        if offset - (start or 0) > _DUBBING_GAP:
            break
        if any(_DUBBING_RE.search(_normalize(line)) for line in frames[offset]):
            start = offset
    return start


def _opening_sequences(
    frames: Mapping[int, Sequence[str]], limit: float
) -> list[tuple[int, int]]:
    """
    Séquences (début, durée) à lire autour des mentions trouvées par la sonde.

    Vide si la vidéo n'a pas de générique de début : seule la fin compte alors.
    """
    seconds: set[int] = set()
    for time, lines in frames.items():
        if any(_OPENING_RE.search(_normalize(line)) for line in lines):
            seconds.update(range(time - _OPENING_BEFORE, time + _OPENING_AFTER))
    wanted = sorted(t for t in seconds if 0 <= t < limit)[:_OPENING_MAX_FRAMES]
    sequences: list[tuple[int, int]] = []
    for time in wanted:
        first, length = sequences[-1] if sequences else (time, 0)
        if time == first + length and 0 < length < _SEQUENCE_LENGTH:
            sequences[-1] = (first, length + 1)
        else:
            sequences.append((time, 1))
    return sequences


def missing_prerequisites() -> str:
    """Ce qui manque pour lire un générique, avec la marche à suivre (vide si rien)."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        return "ffmpeg est absent (sudo apt install ffmpeg)"
    install = "sudo apt install tesseract-ocr tesseract-ocr-fra"
    if not shutil.which("tesseract"):
        return f"Tesseract est absent ({install})"
    try:
        listing = subprocess.run(
            ["tesseract", "--list-langs"], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        logger.warning(f"Tesseract ne répond pas : {e}")
        return "Tesseract ne répond pas"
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
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    return output if process.returncode == 0 else b""


class CreditsReader:
    """Lit le texte affiché dans une zone d'une vidéo (voir ``_ZONES``)."""

    def __init__(self) -> None:
        self._ffmpeg = asyncio.Semaphore(_MAX_FFMPEG)
        self._tesseract = asyncio.Semaphore(_MAX_TESSERACT)
        # Lignes lues à la fin de chaque vidéo, par distance à la fin
        self._ends: dict[Path, dict[int, list[str]]] = {}

    async def read(self, path: Path, zone: str, lines: list[str]) -> None:
        """
        Ajoute à ``lines`` le texte de la zone, au fil de la lecture.

        « before_dubbing » se lit après « last_minute » et « end », qui repèrent les
        crédits de doublage ; sans doublage, rien n'est lu. « opening » sonde le début
        puis ne lit finement que l'endroit du générique, s'il y en a un.

        La vidéo n'est que lue ; les images passent en mémoire, sans fichier
        temporaire. En cas d'interruption, les lignes déjà lues restent acquises.
        """
        shift = 0
        if zone == "before_dubbing":
            shift = dubbing_start(self._ends.get(path, {})) or 0
            if not shift:
                return

        output = await _run(
            *("ffprobe", "-v", "error", "-show_entries", "format=duration"),
            *("-of", "csv=p=0", media_url(path)),
        )
        try:
            duration = float(output)
        except ValueError:
            logger.warning(f"Durée illisible, générique non lu : {path.name}")
            return

        offsets = range(*_ZONES[zone])
        if zone == "opening":
            # Sans relire ce que la fin couvre déjà sur une vidéo courte
            limit = duration - _ZONES["end"][1]
            probe = {o: float(o) for o in offsets if o < limit}
            frames = await self._read_frames(path, probe, lines, title_card=True)
            async with asyncio.TaskGroup() as group:
                for first, length in _opening_sequences(frames, limit):
                    group.create_task(self._read_sequence(path, first, length, lines))
            return

        end = duration - shift
        times = {o: end - o for o in offsets if end > o}
        frames = await self._read_frames(path, times, lines)
        if zone in ("last_minute", "end"):
            self._ends.setdefault(path, {}).update(frames)

    async def _read_frames(
        self,
        path: Path,
        times: Mapping[int, float],
        lines: list[str],
        title_card: bool = False,
    ) -> dict[int, list[str]]:
        """Lit plusieurs images et rend les lignes de chacune, sous la même clé."""
        async with asyncio.TaskGroup() as group:
            tasks = {
                key: group.create_task(self._read_frame(path, time, lines, title_card))
                for key, time in times.items()
            }
        return {key: task.result() for key, task in tasks.items()}

    async def _read_frame(
        self, path: Path, time: float, lines: list[str], title_card: bool = False
    ) -> list[str]:
        """Lit une image, ajoute son texte à ``lines`` et le rend."""
        async with self._ffmpeg:
            image = await _run(
                *("ffmpeg", "-v", "error", "-ss", f"{time:.2f}"),
                *("-i", media_url(path)),
                *("-frames:v", "1", "-vf", _TITLE_CARD if title_card else _SCALE),
                *("-f", "image2pipe", "-c:v", "png", "-"),
            )
        return await self._read_image(image, lines) if image else []

    async def _read_sequence(
        self, path: Path, first: int, length: int, lines: list[str]
    ) -> None:
        """Lit une image par seconde sur une séquence du générique de début."""
        async with self._ffmpeg:
            output = await _run(
                *("ffmpeg", "-v", "error", "-ss", str(first), "-t", str(length)),
                *("-i", media_url(path), "-vf", f"fps=1,{_TITLE_CARD}"),
                *("-f", "image2pipe", "-c:v", "png", "-"),
            )
        async with asyncio.TaskGroup() as group:
            for image in output.split(_PNG)[1:]:
                group.create_task(self._read_image(_PNG + image, lines))

    async def _read_image(self, image: bytes, lines: list[str]) -> list[str]:
        """Passe une image à Tesseract, ajoute son texte à ``lines`` et le rend."""
        async with self._tesseract:
            text = await _run(
                *("env", "OMP_THREAD_LIMIT=1", "tesseract", "stdin", "stdout"),
                *("-l", "+".join(_LANGUAGES), "--psm", "11"),
                stdin=image,
            )
        read = text.decode("utf-8", errors="replace").splitlines()
        lines.extend([*read, FRAME_BREAK])
        return read


def _episode_key(filename: str) -> Optional[tuple]:
    """(titre, année, saison) d'un épisode, None si ce n'en est pas un."""
    match = _SEASON_RE.search(filename)
    if not match:
        return None
    title = filename_title(filename).lower().strip()
    year = guessit(filename).get("year")
    return (title, year, int(match.group(1))) if title else None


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

    Lit la dernière minute (l'année du copyright y suffit souvent pour un film),
    puis les zones suivantes tant que la preuve n'est pas forte,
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
    title = filename_title(path.name)

    def judge() -> CreditsVerdict:
        if is_series:
            return decide(candidates, lines)
        return decide_movie(candidates, lines, title)

    verdict = judge()
    zones = _SERIES_ZONES if is_series else _MOVIE_ZONES
    if not any(c.names for c in candidates):
        if is_series:
            return verdict
        zones = ("last_minute", "end")  # seule l'année peut conclure

    reader = reader or CreditsReader()
    files = [path]
    if is_series:
        files += await asyncio.to_thread(sibling_episodes, path)

    for count, file in enumerate(files, start=1):
        try:
            async with asyncio.timeout(timeout):
                for zone in zones:
                    if zone == "opening":
                        try:
                            async with asyncio.timeout(timeout * _OPENING_SHARE):
                                await reader.read(file, zone, lines)
                        except TimeoutError:
                            logger.info(f"Générique de début écourté : {file.name}")
                    else:
                        await reader.read(file, zone, lines)
                    verdict = judge()
                    if verdict.is_strong:
                        break
        except TimeoutError:
            logger.warning(f"Lecture du générique interrompue : {file.name}")
            verdict = judge()
            if verdict.recommended and not verdict.is_strong:
                verdict.withhold("lecture interrompue avant une preuve suffisante")
        verdict.files_read = count
        if verdict.recommended:
            break
    return verdict
