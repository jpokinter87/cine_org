"""
Backend lecteur DuneHD : pilotage complet d'un media player Dune HD via son
API HTTP `/cgi-bin/do` (lecture avec position de départ, état en temps réel,
pause/reprise, avance/retour, changement de pistes audio/sous-titres, volume, stop).

Le fichier local (dans storage/Films/... ou storage/Séries/...) est traduit en
URL SMB pointant vers le partage exporté par le serveur de fichiers. Le Dune
lit ensuite directement l'URL SMB sur le réseau local.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from xml.etree import ElementTree as ET

import httpx
from loguru import logger

_AUDIO_TRACK_RE = re.compile(r"^audio_track\.(\d+)\.(\w+)$")
_SUB_TRACK_RE = re.compile(r"^subtitles_track\.(\d+)\.(\w+)$")
_PLAYING_STATES = frozenset({"file_playback", "dvd_playback", "bluray_playback"})


@dataclass(frozen=True)
class DuneHDResult:
    """Résultat d'une commande HTTP Dune."""

    ok: bool
    player_state: Optional[str]
    error: Optional[str]


@dataclass(frozen=True)
class DuneHDTrack:
    """Piste audio ou sous-titres exposée par `cmd=status`."""

    index: int
    lang: str
    codec: Optional[str] = None
    name: Optional[str] = None

    @property
    def label(self) -> str:
        lang = (self.lang or self.name or f"Piste {self.index}").upper()
        parts: list[str] = [lang]
        if self.name and self.name.upper() != lang:
            parts.append(self.name)
        if self.codec:
            parts.append(f"({self.codec})")
        return " ".join(parts)


@dataclass
class DuneHDStatus:
    """État détaillé de lecture renvoyé par `cmd=status`."""

    ok: bool
    player_state: Optional[str] = None
    playback_state: Optional[str] = None
    playback_speed: int = 0
    position_seconds: int = 0
    duration_seconds: int = 0
    volume: Optional[int] = None
    audio_tracks: list[DuneHDTrack] = field(default_factory=list)
    current_audio_track: Optional[int] = None
    subtitle_tracks: list[DuneHDTrack] = field(default_factory=list)
    current_subtitle_track: Optional[int] = None
    error: Optional[str] = None

    @property
    def is_playing(self) -> bool:
        return self.ok and self.player_state in _PLAYING_STATES

    @property
    def is_paused(self) -> bool:
        if not self.is_playing:
            return False
        if self.playback_state == "paused":
            return True
        return self.playback_speed == 0 and self.playback_state not in (
            "playing",
            "buffering",
            "initializing",
        )

    @property
    def progress_percent(self) -> int:
        if self.duration_seconds <= 0:
            return 0
        return min(
            100, max(0, int(round(100 * self.position_seconds / self.duration_seconds)))
        )


class DuneHDMappingError(ValueError):
    """Levée quand un chemin local ne peut pas être traduit en URL SMB."""


def map_to_smb(local_path: Path, profile: dict) -> str:
    """Traduit un chemin local vers une URL SMB selon le profil DuneHD.

    Détecte automatiquement si le chemin concerne un film ou une série via le
    segment `Films` ou `Séries` (ou `Series` pour la variante anglaise). Remplace
    la portion locale par le préfixe SMB correspondant.

    Retourne l'URL SMB brute (non-encodée) — httpx se charge de l'encoding
    lorsqu'elle est passée via `params=`.
    """
    path_str = str(local_path).replace("\\", "/")

    movies_prefix = profile.get("smb_movies_prefix")
    series_prefix = profile.get("smb_series_prefix")

    # On cherche le premier marqueur de type dans le chemin
    for marker, prefix in (
        ("/Films/", movies_prefix),
        ("/Séries/", series_prefix),
        ("/Series/", series_prefix),
    ):
        idx = path_str.find(marker)
        if idx >= 0:
            if not prefix:
                raise DuneHDMappingError(
                    f"Préfixe SMB manquant pour le type détecté via {marker.strip('/')}"
                )
            suffix = path_str[idx + len(marker) :]
            return f"{prefix.rstrip('/')}/{suffix}"

    raise DuneHDMappingError(
        f"Chemin non reconnu (ni Films/ ni Séries/) : {local_path}"
    )


def _parse_xml_params(xml_text: str) -> tuple[dict[str, str], Optional[str]]:
    """Parse les balises `<param name="..." value="..."/>` d'une réponse Dune."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        return {}, f"XML invalide : {exc}"
    params = {
        p.get("name", ""): p.get("value", "")
        for p in root.findall("param")
        if p.get("name")
    }
    return params, None


def _is_dune_response_ok(params: dict[str, str]) -> bool:
    """Vérifie si une réponse XML DuneHD représente un succès.

    Sur les firmwares récents (``protocol_version="6"``, ex. Dune HD AV1 4K r24),
    ``cmd=status`` renvoie un XML valide sans balise ``command_status="ok"`` ;
    l'absence d'erreur avec présence de ``protocol_version`` ou ``player_state``
    vaut succès.
    """
    if not params:
        return False
    if params.get("error_kind") or params.get("error_description"):
        return False
    status = params.get("command_status")
    if status is not None:
        return status == "ok"
    return "protocol_version" in params or "player_state" in params


def _parse_dune_xml(xml_text: str) -> DuneHDResult:
    """Parse la réponse XML du Dune et extrait les champs clés."""
    params, err = _parse_xml_params(xml_text)
    if err:
        return DuneHDResult(ok=False, player_state=None, error=err)

    if _is_dune_response_ok(params):
        return DuneHDResult(
            ok=True,
            player_state=params.get("player_state"),
            error=None,
        )
    status = params.get("command_status")
    return DuneHDResult(
        ok=False,
        player_state=params.get("player_state"),
        error=params.get("error_description") or f"command_status={status}",
    )


def _safe_int(raw: Optional[str], default: Optional[int] = None) -> Optional[int]:
    if raw is None or raw == "":
        return default
    try:
        return int(float(raw))
    except ValueError:
        return default


def _parse_tracks(
    params: dict[str, str], pattern: re.Pattern[str]
) -> list[DuneHDTrack]:
    by_idx: dict[int, dict[str, str]] = {}
    for key, val in params.items():
        match = pattern.match(key)
        if match:
            idx = int(match.group(1))
            attr = match.group(2)
            by_idx.setdefault(idx, {})[attr] = val
    tracks: list[DuneHDTrack] = []
    for idx in sorted(by_idx):
        info = by_idx[idx]
        tracks.append(
            DuneHDTrack(
                index=idx,
                lang=info.get("lang") or info.get("name") or f"Piste {idx}",
                codec=info.get("codec"),
                name=info.get("name") or info.get("title"),
            )
        )
    return tracks


def _parse_dune_status(xml_text: str) -> DuneHDStatus:
    """Parse la réponse XML de `cmd=status` en DuneHDStatus structuré."""
    params, err = _parse_xml_params(xml_text)
    if err:
        return DuneHDStatus(ok=False, error=err)
    if not _is_dune_response_ok(params):
        return DuneHDStatus(
            ok=False,
            player_state=params.get("player_state"),
            error=params.get("error_description")
            or f"command_status={params.get('command_status')}",
        )

    raw_pos = _safe_int(params.get("playback_position"), 0) or 0
    raw_dur = _safe_int(params.get("playback_duration"), 0) or 0
    return DuneHDStatus(
        ok=True,
        player_state=params.get("player_state"),
        playback_state=params.get("playback_state"),
        playback_speed=_safe_int(params.get("playback_speed"), 0) or 0,
        position_seconds=max(0, raw_pos),
        duration_seconds=max(0, raw_dur),
        volume=_safe_int(params.get("playback_volume")),
        audio_tracks=_parse_tracks(params, _AUDIO_TRACK_RE),
        current_audio_track=_safe_int(params.get("audio_track")),
        subtitle_tracks=_parse_tracks(params, _SUB_TRACK_RE),
        current_subtitle_track=_safe_int(params.get("subtitles_track")),
    )


class DuneHDPlayer:
    """Client HTTP léger pour piloter un Dune HD via `/cgi-bin/do`."""

    # Timeout étendu pour start_file_playback (réveil de veille + ouverture SMB 4K)
    PLAY_TIMEOUT: float = 12.0

    def __init__(self, profile: dict, timeout: float = 5.0) -> None:
        if profile.get("type") != "dunehd":
            raise ValueError(
                f"DuneHDPlayer requiert un profil type='dunehd', reçu : {profile.get('type')}"
            )
        if not profile.get("ip"):
            raise ValueError("Profil DuneHD sans IP configurée")
        self.profile = profile
        self.timeout = timeout

    @property
    def _base_url(self) -> str:
        return f"http://{self.profile['ip']}/cgi-bin/do"

    def _call_raw(
        self, params: dict[str, str], *, timeout: Optional[float] = None
    ) -> tuple[Optional[str], Optional[str]]:
        effective_timeout = self.timeout if timeout is None else timeout
        try:
            response = httpx.get(
                self._base_url, params=params, timeout=effective_timeout
            )
        except httpx.TimeoutException:
            msg = f"Timeout (>{effective_timeout}s) lors de l'appel au Dune {self.profile['ip']}"
            logger.error(msg)
            return None, msg
        except httpx.HTTPError as exc:
            msg = f"Erreur réseau Dune {self.profile['ip']} : {exc}"
            logger.error(msg)
            return None, msg

        if response.status_code != 200:
            msg = f"Dune HTTP {response.status_code}"
            logger.warning(msg)
            return None, msg

        return response.text, None

    def _command(
        self, params: dict[str, str], *, timeout: Optional[float] = None
    ) -> DuneHDResult:
        text_body, err = self._call_raw(params, timeout=timeout)
        if err is not None or text_body is None:
            return DuneHDResult(ok=False, player_state=None, error=err)
        result = _parse_dune_xml(text_body)
        if not result.ok:
            logger.warning(
                f"DuneHD a refusé la commande : {result.error} (state={result.player_state})"
            )
        return result

    def play(self, file_path: Path, start_seconds: int = 0) -> DuneHDResult:
        """Envoie au Dune l'ordre de lire le fichier donné (optionnellement à une position)."""
        try:
            smb_url = map_to_smb(file_path, self.profile)
        except DuneHDMappingError as exc:
            logger.warning(f"Mapping SMB impossible pour {file_path} : {exc}")
            return DuneHDResult(ok=False, player_state=None, error=str(exc))

        params: dict[str, str] = {"cmd": "start_file_playback", "media_url": smb_url}
        if start_seconds and start_seconds > 0:
            params["position"] = str(int(start_seconds))

        logger.info(
            f"DuneHD play → {self.profile.get('name', '?')} ({self.profile['ip']}) : {smb_url}"
        )
        return self._command(params, timeout=max(self.timeout, self.PLAY_TIMEOUT))

    def get_status(self) -> DuneHDStatus:
        """Interroge `cmd=status` pour récupérer l'état courant, la position et les pistes."""
        text_body, err = self._call_raw({"cmd": "status"})
        if err is not None or text_body is None:
            return DuneHDStatus(ok=False, error=err)
        return _parse_dune_status(text_body)

    def pause(self) -> DuneHDResult:
        """Met la lecture en pause (`speed=0`)."""
        return self._command({"cmd": "set_playback_state", "speed": "0"})

    def resume(self) -> DuneHDResult:
        """Reprend la lecture normale (`speed=256`)."""
        return self._command({"cmd": "set_playback_state", "speed": "256"})

    def toggle_play_pause(self) -> DuneHDResult:
        """Bascule pause/reprise selon l'état courant du DuneHD."""
        status = self.get_status()
        if not status.ok:
            return DuneHDResult(
                ok=False, player_state=status.player_state, error=status.error
            )
        return self.resume() if status.is_paused else self.pause()

    def stop(self) -> DuneHDResult:
        """Arrête la lecture et ramène le DuneHD sur l'écran principal."""
        return self._command({"cmd": "main_screen"})

    def seek(self, position_seconds: int) -> DuneHDResult:
        """Positionne la lecture à un instant précis (en secondes) via `set_playback_state`."""
        pos = max(0, int(position_seconds))
        return self._command({"cmd": "set_playback_state", "position": str(pos)})

    def seek_relative(self, delta_seconds: int) -> DuneHDResult:
        """Avance ou recule de `delta_seconds` à partir de la position courante."""
        status = self.get_status()
        if not status.ok:
            return DuneHDResult(
                ok=False, player_state=status.player_state, error=status.error
            )
        target = max(0, status.position_seconds + int(delta_seconds))
        if status.duration_seconds > 0:
            target = min(status.duration_seconds, target)
        return self.seek(target)

    def set_audio_track(self, track_index: int) -> DuneHDResult:
        """Sélectionne la piste audio par son index DuneHD."""
        return self._command(
            {"cmd": "set_playback_state", "audio_track": str(int(track_index))}
        )

    def set_subtitle_track(self, track_index: int) -> DuneHDResult:
        """Sélectionne la piste de sous-titres (`-1` pour désactiver)."""
        idx = int(track_index)
        res = self._command({"cmd": "set_playback_state", "subtitles_track": str(idx)})
        if idx < 0 and not res.ok:
            # Certains firmwares utilisent subtitles_enabled=0 plutôt que -1
            return self._command(
                {"cmd": "set_playback_state", "subtitles_enabled": "0"}
            )
        return res

    def set_volume(self, volume: int) -> DuneHDResult:
        """Règle le volume du DuneHD (0-100)."""
        level = min(100, max(0, int(volume)))
        return self._command({"cmd": "set_playback_state", "volume": str(level)})
