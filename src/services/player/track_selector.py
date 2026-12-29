"""Enrichissement des pistes audio/sous-titres (ffprobe) et sélection automatique par langue.

Règles de sélection par défaut :
- Si une piste audio française (non-AD, non-commentaire) existe :
  audio FR (VFF prioritaire sur VFQ) + sous-titres FR Forcés s'ils existent, sinon Aucun (-1).
- Sinon (VO / VOSTFR) :
  audio originale (default/original, sinon 1re piste non-commentaire) + sous-titres FR Complet
  (repli sur FR SDH, puis 1er FR non forcé).
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from loguru import logger

_LANG_MAP = {
    "fr": "fr",
    "fre": "fr",
    "fra": "fr",
    "french": "fr",
    "français": "fr",
    "francais": "fr",
    "en": "en",
    "eng": "en",
    "english": "en",
    "anglais": "en",
    "es": "es",
    "spa": "es",
    "de": "de",
    "ger": "de",
    "deu": "de",
    "it": "it",
    "ita": "it",
    "ja": "ja",
    "jpn": "ja",
    "ko": "ko",
    "kor": "ko",
    "pt": "pt",
    "por": "pt",
    "ru": "ru",
    "rus": "ru",
    "zh": "zh",
    "chi": "zh",
    "zho": "zh",
    "nl": "nl",
    "dut": "nl",
    "nld": "nl",
    "pl": "pl",
    "pol": "pl",
}

_FORCED_RE = re.compile(r"\b(forced|forc[eé]s?)\b", re.IGNORECASE)
_SDH_RE = re.compile(r"\b(sdh|malentendants?|sourd|cc|hi)\b", re.IGNORECASE)
_COMMENT_RE = re.compile(r"\b(comment(ary|aires?)?|director)\b", re.IGNORECASE)
_AD_RE = re.compile(r"\b(ad|audiodescription|audio[\s_-]?desc|visual)\b", re.IGNORECASE)
_VFF_RE = re.compile(r"\b(vff|truefrench|france)\b", re.IGNORECASE)
_VFQ_RE = re.compile(r"\b(vfq|qu[eé]bec|canada|canadian)\b", re.IGNORECASE)
_LEADING_LANG_RE = re.compile(
    r"^(french|fran[cç]ais|fre|fra|fr|english|anglais|eng|en|spanish|espagnol|spa|german|deutsch|ger|italian|italien|ita|japanese|japonais|jpn)\b[\s:\-·–—]*",
    re.IGNORECASE,
)

_CODEC_LABELS = {
    "eac3": "DDP",
    "ac3": "AC3",
    "dts": "DTS",
    "truehd": "TrueHD",
    "aac": "AAC",
    "flac": "FLAC",
    "opus": "Opus",
    "mp3": "MP3",
    "subrip": "SRT",
    "ass": "ASS",
    "hdmv_pgs_subtitle": "PGS",
    "dvd_subtitle": "VobSub",
    "webvtt": "VTT",
}


def normalize_lang(raw: Optional[str]) -> str:
    """Normalise un code ou nom de langue vers un code ISO 2 lettres en minuscules."""
    if not raw:
        return ""
    cleaned = raw.strip().lower()
    if cleaned in ("und", "unknown", ""):
        return ""
    if cleaned in _LANG_MAP:
        return _LANG_MAP[cleaned]
    prefix = cleaned.split("-")[0].split("_")[0]
    return _LANG_MAP.get(prefix, prefix[:3])


def _clean_title(title: str) -> str:
    """Retire le nom de langue redondant en début de titre MKV."""
    if not title:
        return ""
    cleaned = _LEADING_LANG_RE.sub("", title.strip()).strip(" -·–—:")
    return cleaned


def _format_codec(codec: Optional[str]) -> str:
    if not codec:
        return ""
    return _CODEC_LABELS.get(codec.lower(), codec.upper())


def _format_channels(channels: Optional[int]) -> str:
    if not channels:
        return ""
    mapping = {1: "1.0", 2: "2.0", 6: "5.1", 8: "7.1"}
    return mapping.get(channels, f"{channels}ch")


@dataclass(frozen=True)
class AudioTrackInfo:
    """Métadonnées d'une piste audio issue du conteneur vidéo."""

    index: int
    lang: str
    title: str = ""
    codec: str = ""
    channels: Optional[int] = None
    is_default: bool = False
    is_original: bool = False
    is_commentary: bool = False
    is_audio_description: bool = False

    @property
    def is_vff(self) -> bool:
        return bool(_VFF_RE.search(self.title))

    @property
    def is_vfq(self) -> bool:
        return bool(_VFQ_RE.search(self.title))

    def format_label(self) -> str:
        lang_code = self.lang.upper() if self.lang else f"Piste {self.index + 1}"
        details: list[str] = []
        if self.is_audio_description:
            details.append("AD")
        elif self.is_commentary:
            details.append("Commentaires")

        cleaned = _clean_title(self.title)
        if cleaned:
            details.append(cleaned)
        else:
            codec_lbl = _format_codec(self.codec)
            ch_lbl = _format_channels(self.channels)
            tech = " ".join(p for p in (codec_lbl, ch_lbl) if p)
            if tech:
                details.append(tech)

        if details:
            return f"{lang_code} · {' · '.join(details)}"
        return lang_code


@dataclass(frozen=True)
class SubtitleTrackInfo:
    """Métadonnées d'une piste de sous-titres issue du conteneur vidéo."""

    index: int
    lang: str
    title: str = ""
    codec: str = ""
    is_default: bool = False
    is_forced: bool = False
    is_sdh: bool = False
    is_commentary: bool = False

    def format_label(self) -> str:
        lang_code = self.lang.upper() if self.lang else f"Piste {self.index + 1}"
        kind: str
        if self.is_forced:
            kind = "Forcé"
        elif self.is_sdh:
            kind = "SDH"
        elif self.is_commentary:
            kind = "Commentaires"
        else:
            cleaned = _clean_title(self.title)
            if cleaned and cleaned.lower() not in (
                "full",
                "complet",
                "complete",
                "normal",
            ):
                kind = cleaned
            else:
                kind = "Complet"
        return f"{lang_code} — {kind}"


@dataclass(frozen=True)
class MediaTracks:
    """Ensemble des pistes audio et sous-titres d'un fichier vidéo."""

    audio: list[AudioTrackInfo] = field(default_factory=list)
    subtitles: list[SubtitleTrackInfo] = field(default_factory=list)


@dataclass(frozen=True)
class TrackSelection:
    """Pistes recommandées (0-based ; subtitle_index=-1 signifie Aucun, None signifie ne pas toucher)."""

    audio_index: Optional[int] = None
    subtitle_index: Optional[int] = None


def parse_ffprobe_streams(streams: list[dict]) -> MediaTracks:
    """Parse la liste JSON `streams` de `ffprobe` en `MediaTracks`."""
    audio: list[AudioTrackInfo] = []
    subtitles: list[SubtitleTrackInfo] = []

    for st in streams:
        ctype = st.get("codec_type")
        tags = st.get("tags") or {}
        disp = st.get("disposition") or {}
        title = str(tags.get("title") or tags.get("TITLE") or "").strip()
        raw_lang = tags.get("language") or tags.get("LANGUAGE") or ""
        lang = normalize_lang(raw_lang)
        if not lang and title:
            # Si le tag language est absent/und mais le titre commence par la langue
            first_word = title.split()[0]
            lang = normalize_lang(first_word) if first_word.lower() in _LANG_MAP else ""
        codec = str(st.get("codec_name") or "").strip()

        if ctype == "audio":
            audio.append(
                AudioTrackInfo(
                    index=len(audio),
                    lang=lang,
                    title=title,
                    codec=codec,
                    channels=st.get("channels"),
                    is_default=bool(disp.get("default")),
                    is_original=bool(disp.get("original")),
                    is_commentary=bool(
                        disp.get("comment") or _COMMENT_RE.search(title)
                    ),
                    is_audio_description=bool(
                        disp.get("visual_impaired") or _AD_RE.search(title)
                    ),
                )
            )
        elif ctype == "subtitle":
            subtitles.append(
                SubtitleTrackInfo(
                    index=len(subtitles),
                    lang=lang,
                    title=title,
                    codec=codec,
                    is_default=bool(disp.get("default")),
                    is_forced=bool(disp.get("forced") or _FORCED_RE.search(title)),
                    is_sdh=bool(disp.get("hearing_impaired") or _SDH_RE.search(title)),
                    is_commentary=bool(
                        disp.get("comment") or _COMMENT_RE.search(title)
                    ),
                )
            )

    return MediaTracks(audio=audio, subtitles=subtitles)


def probe_media_tracks(file_path: Optional[Path], timeout: float = 4.0) -> MediaTracks:
    """Interroge `ffprobe` sur un fichier vidéo local/NAS pour extraire ses pistes."""
    if not file_path:
        return MediaTracks()
    path = Path(file_path)
    if not path.exists():
        return MediaTracks()
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_streams",
                str(path),
            ],
            text=True,
            timeout=timeout,
        )
        data = json.loads(out)
        return parse_ffprobe_streams(data.get("streams", []))
    except Exception as exc:
        logger.debug("ffprobe pistes ignoré pour {} : {}", path.name, exc)
        return MediaTracks()


def choose_preferred_tracks(
    tracks: MediaTracks, app_lang: str = "fr"
) -> TrackSelection:
    """Choisit les pistes audio et sous-titres par défaut selon la politique CineOrg.

    - Audio FR disponible → FR (VFF > VFQ, hors AD/commentaires) + ST FR Forcé (ou Aucun = -1).
    - Pas d'audio FR (VO/VOSTFR) → audio originale + ST FR Complet (repli FR SDH).
    """
    if not tracks.audio and not tracks.subtitles:
        return TrackSelection()

    lang = normalize_lang(app_lang) or "fr"

    # 1) Chercher une piste audio dans la langue de l'application (hors AD et commentaires)
    fr_audios = [
        a
        for a in tracks.audio
        if a.lang == lang and not a.is_audio_description and not a.is_commentary
    ]

    if fr_audios:
        # Priorité : VFF > neutre > VFQ, puis ordre du fichier
        def _audio_rank(a: AudioTrackInfo) -> tuple[int, int]:
            if a.is_vff:
                return (0, a.index)
            if a.is_vfq:
                return (2, a.index)
            return (1, a.index)

        chosen_audio = min(fr_audios, key=_audio_rank).index

        # Sous-titres : FR Forcé si disponible, sinon désactivés (-1)
        forced_fr = next(
            (
                s
                for s in tracks.subtitles
                if s.lang == lang and s.is_forced and not s.is_commentary
            ),
            None,
        )
        chosen_sub = forced_fr.index if forced_fr is not None else -1
        return TrackSelection(audio_index=chosen_audio, subtitle_index=chosen_sub)

    # 2) Cas VO / VOSTFR : pas d'audio FR → garder la langue originale + ST FR Complet
    normal_audios = [
        a for a in tracks.audio if not a.is_audio_description and not a.is_commentary
    ]
    pool = normal_audios or tracks.audio
    chosen_audio_vo: Optional[int] = None
    if pool:
        orig = next((a for a in pool if a.is_original), None)
        default_a = next((a for a in pool if a.is_default), None)
        chosen_audio_vo = (orig or default_a or pool[0]).index

    fr_subs = [
        s
        for s in tracks.subtitles
        if s.lang == lang and not s.is_forced and not s.is_commentary
    ]
    chosen_sub_vo: Optional[int] = None
    if fr_subs:
        full_non_sdh = next((s for s in fr_subs if not s.is_sdh), None)
        chosen_sub_vo = (full_non_sdh or fr_subs[0]).index

    return TrackSelection(audio_index=chosen_audio_vo, subtitle_index=chosen_sub_vo)


def _dedupe_labels(entries: list[tuple[int, str, str]]) -> list[tuple[int, str]]:
    """Dédoublonne les libellés identiques en ajoutant le codec ou un index (#2)."""
    counts: dict[str, int] = {}
    for _, label, _ in entries:
        counts[label] = counts.get(label, 0) + 1

    # 1re passe : si collision, ajouter le codec s'il différencie
    refined: list[tuple[int, str]] = []
    for idx, label, codec in entries:
        if counts[label] > 1 and codec:
            refined.append((idx, f"{label} ({_format_codec(codec)})"))
        else:
            refined.append((idx, label))

    # 2e passe : s'il reste des doublons exacts, numéroter #1, #2...
    counts2: dict[str, int] = {}
    for _, label in refined:
        counts2[label] = counts2.get(label, 0) + 1
    seen: dict[str, int] = {}
    result: list[tuple[int, str]] = []
    for idx, label in refined:
        if counts2[label] > 1:
            seen[label] = seen.get(label, 0) + 1
            result.append((idx, f"{label} #{seen[label]}"))
        else:
            result.append((idx, label))
    return result


def build_display_tracks(
    dune_tracks: list,
    probed_tracks: list[AudioTrackInfo] | list[SubtitleTrackInfo],
) -> list[dict]:
    """Fusionne les pistes DuneHD (`cmd=status`) avec les métadonnées enrichies `ffprobe`.

    Retourne une liste de dicts ``{"index": int, "label": str}`` garantissant
    des libellés distincts et lisibles dans le sélecteur UI.
    """
    probed_by_idx = {t.index: t for t in probed_tracks}
    raw_entries: list[tuple[int, str, str]] = []

    for pos, dt in enumerate(dune_tracks):
        # Les index DuneHD sont typiquement 0-based (ou parfois 1-based selon firmware)
        probed = probed_by_idx.get(dt.index)
        if probed is None and pos < len(probed_tracks):
            probed = probed_tracks[pos]
        if probed is not None:
            raw_entries.append((dt.index, probed.format_label(), probed.codec))
        else:
            raw_entries.append((dt.index, dt.label, dt.codec or ""))

    deduped = _dedupe_labels(raw_entries)
    return [{"index": idx, "label": label} for idx, label in deduped]
