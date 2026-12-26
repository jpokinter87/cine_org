"""
Fusion sans réencodage des parties d'un épisode (ffmpeg concat).

Le résultat est écrit sous un nom temporaire ignoré du scan, contrôlé (durée,
pistes, cadence et décodage à la jointure), puis renommé. Un échec ne laisse
rien sur le disque.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from loguru import logger

PROBE_TIMEOUT = 120
MERGE_TIMEOUT = 2 * 3600
DURATION_TOLERANCE = 1.0  # secondes, par partie
FREE_SPACE_MARGIN = 1.05
TEMP_SUFFIX = ".fusion.part"

_KIND_LABELS = {"video": "vidéo", "audio": "audio", "subtitle": "sous-titres"}


class MergeError(Exception):
    """Fusion impossible ou résultat non conforme ; message pour l'utilisateur."""


@dataclass(frozen=True)
class Track:
    """Une piste, avec ce qui doit être identique d'une partie à l'autre."""

    index: int
    kind: str
    signature: tuple
    label: str


@dataclass(frozen=True)
class MediaProbe:
    """Pistes et durée d'un fichier vidéo."""

    path: Path
    duration: float
    frame_seconds: float
    tracks: tuple[Track, ...]
    # Début du conteneur : 0 en MKV, souvent plus en TS
    start: float = 0.0
    # Pièces jointes (polices des sous-titres) : (index, nom)
    attachments: tuple[tuple[int, str], ...] = ()


def media_url(path: Path) -> str:
    """Chemin sans ambiguïté pour ffmpeg (ni option, ni protocole)."""
    return f"file:{os.path.abspath(path)}"


def _run(command: list[str], timeout: int) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError as exc:
        raise MergeError(f"{command[0]} n'est pas installé") from exc
    except subprocess.TimeoutExpired as exc:
        raise MergeError(f"{command[0]} n'a pas répondu à temps") from exc


def _parse_json(output: str, path: Path) -> dict:
    """Sortie JSON de ffprobe ; une sortie tronquée vaut fichier illisible."""
    try:
        return json.loads(output)
    except ValueError as exc:
        raise MergeError(f"réponse de ffprobe illisible : {path.name}") from exc


def _number(value) -> float:
    """Nombre rendu par ffprobe, 0 s'il est absent ou vaut « N/A »."""
    try:
        return float(value or 0)
    except ValueError:
        return 0.0


def _track(stream: dict) -> Track:
    kind = stream.get("codec_type", "")
    tags = stream.get("tags") or {}
    disposition = stream.get("disposition") or {}
    language = tags.get("language", "")
    title = tags.get("title", "")
    common = (kind, stream.get("codec_name"), stream.get("profile"))
    if kind == "video":
        details = (
            stream.get("width"),
            stream.get("height"),
            stream.get("pix_fmt"),
            stream.get("avg_frame_rate"),
            stream.get("extradata_hash"),
        )
    elif kind == "audio":
        details = (stream.get("channels"), stream.get("sample_rate"), language)
    else:
        details = (language, title, disposition.get("forced"))
    label = " ".join(
        part for part in (_KIND_LABELS.get(kind, kind), language, title) if part
    )
    return Track(int(stream["index"]), kind, (*common, *details), label)


def probe_media(path: Path) -> MediaProbe:
    """Lit la durée et les pistes d'un fichier (ffprobe)."""
    result = _run(
        [
            "ffprobe", "-v", "error", "-show_format", "-show_streams",
            "-show_data_hash", "md5", "-of", "json", media_url(path),
        ],
        PROBE_TIMEOUT,
    )  # fmt: skip
    if result.returncode != 0:
        raise MergeError(f"fichier illisible : {path.name}")
    data = _parse_json(result.stdout, path)
    streams = [
        s
        for s in data.get("streams", [])
        if not (s.get("disposition") or {}).get("attached_pic")
    ]
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    duration = _number((data.get("format") or {}).get("duration"))
    rate = Fraction(0)
    if video:
        try:
            rate = Fraction(video.get("avg_frame_rate") or "0")
        except (ValueError, ZeroDivisionError):
            pass
    if not duration or not rate:
        raise MergeError(f"durée ou cadence inconnue : {path.name}")
    return MediaProbe(
        path=path,
        duration=duration,
        frame_seconds=float(1 / rate),
        tracks=tuple(_track(s) for s in streams if s.get("codec_type") in _KIND_LABELS),
        start=_number((data.get("format") or {}).get("start_time")),
        attachments=tuple(
            (int(s["index"]), (s.get("tags") or {}).get("filename", ""))
            for s in streams
            if s.get("codec_type") == "attachment"
        ),
    )


def common_tracks(probes: list[MediaProbe]) -> tuple[list[Track], list[str]]:
    """
    Pistes conservées par la fusion et libellés de celles qui seront perdues.

    ffmpeg réunit les pistes par position : une piste n'est gardée que si elle
    est identique à la même position dans toutes les parties.

    Raises:
        MergeError: si les pistes vidéo ou audio diffèrent.
    """

    def _av(probe: MediaProbe) -> list[tuple]:
        return [(t.index, t.signature) for t in probe.tracks if t.kind != "subtitle"]

    if any(_av(p) != _av(probes[0]) for p in probes[1:]):
        raise MergeError("les parties n'ont pas les mêmes pistes vidéo ou audio")

    shared = set.intersection(
        *({(t.index, t.signature) for t in p.tracks} for p in probes)
    )
    kept = [t for t in probes[0].tracks if (t.index, t.signature) in shared]
    dropped = [
        f"{t.label} (dans {p.path.name})"
        for p in probes
        for t in p.tracks
        if (t.index, t.signature) not in shared
    ]
    return kept, dropped


def _video_times(path: Path, start: float, length: float) -> list[float]:
    """Horodatages triés des images d'un intervalle (sans décodage)."""
    # Toujours borner : ffprobe ne lit rien avec un intervalle ouvert
    interval = f"{max(0.0, start):.3f}%+{length:.3f}"
    result = _run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-read_intervals", interval, "-show_entries", "packet=pts_time",
            "-of", "json", media_url(path),
        ],
        PROBE_TIMEOUT,
    )  # fmt: skip
    if result.returncode != 0:
        raise MergeError(f"horodatages illisibles : {path.name}")
    packets = _parse_json(result.stdout, path).get("packets", [])
    return sorted(
        _number(p["pts_time"])
        for p in packets
        if p.get("pts_time") not in (None, "", "N/A")
    )


def _video_duration(probe: MediaProbe) -> float:
    """Fin de la dernière image : la durée à imposer à la jointure."""
    times = _video_times(probe.path, probe.start + probe.duration - 10, 20)
    if not times:
        raise MergeError(f"fin de la vidéo illisible : {probe.path.name}")
    return times[-1] + probe.frame_seconds - probe.start


def merged_filename(first_part: Path, season: int, episode: int) -> str:
    """Nom du fichier fusionné, tiré de celui de la première partie."""
    marker = f"S{season:02d}E{episode:02d}.FUSION"
    stem, count = re.subn(
        r"s\d{1,2}[ ._-]?e\d{1,3}", marker, first_part.stem, count=1, flags=re.I
    )
    if not count:
        stem = f"{first_part.stem}.{marker}"
    return f"{stem}.mkv"


def temp_path(output: Path) -> Path:
    """Nom temporaire d'une fusion en cours (extension ignorée du scan)."""
    return output.with_name(output.name + TEMP_SUFFIX)


def _attachment_args(probes: list[MediaProbe]) -> tuple[list[str], list[str]]:
    """
    Entrées et pistes à ajouter pour garder les polices de toutes les parties.

    La jonction ne transmet pas les pièces jointes : elles sont reprises des
    fichiers d'origine, une seule fois par nom.
    """
    inputs: list[str] = []
    maps: list[str] = []
    seen: set[str] = set()
    for probe in probes:
        new = [a for a in probe.attachments if a[1] and a[1] not in seen]
        if not new:
            continue
        inputs += ["-i", media_url(probe.path)]
        for index, name in new:
            if name not in seen:
                seen.add(name)
                maps += ["-map", f"{len(inputs) // 2}:{index}"]
    return inputs, maps


def _concat_list(probes: list[MediaProbe], durations: list[float]) -> str:
    lines = ["ffconcat version 1.0"]
    for probe, duration in zip(probes, durations, strict=True):
        name = os.path.abspath(probe.path)
        if "\n" in name or "\r" in name:
            raise MergeError("un nom de fichier contient un retour à la ligne")
        escaped = name.replace("'", "'\\''")
        lines += [f"file '{escaped}'", f"duration {duration:.6f}"]
    return "\n".join(lines) + "\n"


def _check(
    output: Path, probes: list[MediaProbe], durations: list[float], kept: list[Track]
) -> None:
    """Contrôle le fichier fusionné ; lève MergeError s'il n'est pas conforme."""
    merged = probe_media(output)
    expected = sum(p.duration for p in probes)
    if abs(merged.duration - expected) > DURATION_TOLERANCE * len(probes):
        raise MergeError(
            f"durée inattendue ({merged.duration:.0f} s au lieu de {expected:.0f} s)"
        )

    def _identity(track: Track) -> tuple:
        return track.kind, track.signature[1]

    if [_identity(t) for t in merged.tracks] != [_identity(t) for t in kept]:
        raise MergeError("pistes manquantes dans le fichier fusionné")

    joint = 0.0
    for duration in durations[:-1]:
        joint += duration
        times = _video_times(output, joint - 5, 10)
        if len(times) < 2 or times[0] > joint or times[-1] < joint:
            raise MergeError("image absente à la jointure")
        gap = max(b - a for a, b in zip(times, times[1:], strict=False))
        if gap > 2.5 * merged.frame_seconds:
            raise MergeError(f"trou de {gap * 1000:.0f} ms à la jointure")
        result = _run(
            [
                "ffmpeg", "-v", "error", "-ss", f"{max(0.0, joint - 5):.3f}",
                "-i", media_url(output), "-t", "10", "-map", "0:v:0", "-map", "0:a?",
                "-f", "null", "-",
            ],
            PROBE_TIMEOUT,
        )  # fmt: skip
        # L'arrondi à la milliseconde du MKV fait protester la sortie « null »
        errors = [
            line
            for line in result.stderr.splitlines()
            if line.strip() and "non monotonically increasing dts" not in line
        ]
        if result.returncode != 0 or errors:
            logger.warning("Décodage à la jointure de {} : {}", output.name, errors[:5])
            raise MergeError("lecture incorrecte à la jointure")


def merge_parts(parts: list[Path], output: Path) -> Path:
    """
    Réunit des fichiers en un seul, sans réencodage.

    Args:
        parts: Parties, dans l'ordre.
        output: Fichier à créer (ne doit pas exister).

    Returns:
        ``output``.

    Raises:
        MergeError: fusion impossible ou non conforme ; rien n'est laissé.
    """
    if os.path.lexists(output):
        raise MergeError(f"le fichier existe déjà : {output.name}")
    probes = [probe_media(p) for p in parts]
    kept, _ = common_tracks(probes)

    needed = int(sum(p.stat().st_size for p in parts) * FREE_SPACE_MARGIN)
    if shutil.disk_usage(output.parent).free < needed:
        raise MergeError("espace disque insuffisant")

    durations = [_video_duration(p) for p in probes]
    temp = temp_path(output)
    try:
        with tempfile.NamedTemporaryFile(
            "w", suffix=".ffconcat", encoding="utf-8"
        ) as listing:
            listing.write(_concat_list(probes, durations))
            listing.flush()
            maps = [arg for t in kept for arg in ("-map", f"0:{t.index}")]
            fonts, font_maps = _attachment_args(probes)
            result = _run(
                [
                    "ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
                    "-i", listing.name, *fonts, *maps, *font_maps, "-c", "copy", "-f", "matroska",
                    media_url(temp),
                ],
                MERGE_TIMEOUT,
            )  # fmt: skip
        if result.returncode != 0:
            logger.warning("Échec ffmpeg {} : {}", output.name, result.stderr[-500:])
            raise MergeError("ffmpeg a échoué")
        _check(temp, probes, durations, kept)
        temp.rename(output)
    except OSError as exc:
        raise MergeError(f"écriture impossible : {exc}") from exc
    finally:
        temp.unlink(missing_ok=True)
    return output
