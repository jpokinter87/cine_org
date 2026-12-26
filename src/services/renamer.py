"""
Service de renommage des fichiers médias.

Ce module fournit les fonctions de génération de noms de fichiers
standardisés pour les films et séries TV.

Format films : Titre (Année) Langue Codec Résolution.ext
Format séries : Titre (Année) - SxxExx - TitreEpisode - Langue Codec Résolution.ext
"""

import unicodedata
from typing import Optional

from pathvalidate import sanitize_filename

from src.core.entities.media import Movie, Series, Episode
from src.core.value_objects.media_info import MediaInfo


# Longueur maximale du nom de fichier (hors extension)
MAX_FILENAME_LENGTH = 200

# Caractères spéciaux à remplacer par un tiret
# Note: pathvalidate gère déjà / \ : * " < > |
# Mais on veut un remplacement explicite par tiret
SPECIAL_CHARS_TO_DASH = frozenset({":", "/", "\\", "*", '"', "<", ">", "|"})

# Placeholder temporaire pour préserver les points de suspension
# Utilise des caractères Unicode rares qui ne seront pas dans un nom de fichier
_ELLIPSIS_PLACEHOLDER = "\u2026"  # Caractère ellipse Unicode ...


def _normalize_ligatures(text: str) -> str:
    """
    Normalise les ligatures françaises.

    Remplace:
    - œ (U+0153) par 'oe'
    - Œ (U+0152) par 'Oe'
    - æ (U+00E6) par 'ae'
    - Æ (U+00C6) par 'Ae'

    Args:
        text: Texte à normaliser.

    Returns:
        Texte avec ligatures remplacées.
    """
    # Remplacement des ligatures avant normalisation NFKC
    # (NFKC ne fait pas ces remplacements)
    replacements = {
        "\u0153": "oe",  # œ -> oe
        "\u0152": "Oe",  # Œ -> Oe
        "\u00e6": "ae",  # æ -> ae
        "\u00c6": "Ae",  # Æ -> Ae
    }
    for ligature, replacement in replacements.items():
        text = text.replace(ligature, replacement)
    return text


def sanitize_for_filesystem(text: str) -> str:
    """
    Nettoie une chaîne pour l'utiliser comme nom de fichier.

    Transformations appliquées :
    - Normalisation Unicode NFKC
    - Remplacement des ligatures (œ->oe, æ->ae)
    - Caractères spéciaux (: / \\ * " < > |) -> tiret
    - Point d'interrogation (?) -> points de suspension (...)
    - Troncature à 200 caractères maximum

    Args:
        text: Texte à nettoyer.

    Returns:
        Texte valide pour un nom de fichier.
    """
    if not text:
        return ""

    # Normalisation Unicode NFKC (compatibilité)
    text = unicodedata.normalize("NFKC", text)

    # Retrait des caractères de format invisibles (catégorie Unicode Cf :
    # marques de direction U+200E/U+200F, espaces de largeur nulle, BOM,
    # trait d'union conditionnel…) : invisibles à l'écran, ils faussent tris,
    # recherches et comparaisons de noms.
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")

    # Normalisation des ligatures françaises
    text = _normalize_ligatures(text)

    # Remplacement des caractères spéciaux par tiret
    for char in SPECIAL_CHARS_TO_DASH:
        text = text.replace(char, "-")

    # Remplacement du point d'interrogation par placeholder ellipse
    # (pour éviter que pathvalidate supprime les points finaux)
    text = text.replace("?", _ELLIPSIS_PLACEHOLDER)

    # Utilisation de pathvalidate pour le reste (nettoyage plateforme universelle)
    # replacement_text="" car on a déjà fait nos remplacements
    text = sanitize_filename(text, platform="universal", replacement_text="")

    # Restauration des ellipses (placeholder -> ...)
    text = text.replace(_ELLIPSIS_PLACEHOLDER, "...")

    # Troncature à la longueur maximale
    if len(text) > MAX_FILENAME_LENGTH:
        text = text[:MAX_FILENAME_LENGTH]

    return text


def format_language_code(languages: tuple[str, ...]) -> str:
    """
    Formate les codes de langue pour le nom de fichier.

    Règles :
    - Vide -> ""
    - Une langue -> code ISO en majuscules (FR, EN, DE)
    - Plusieurs langues -> "MULTi"

    Args:
        languages: Tuple des codes de langue ISO 639-1.

    Returns:
        Code formaté ou chaîne vide.
    """
    if not languages:
        return ""

    if len(languages) == 1:
        return languages[0].upper()

    return "MULTi"


def _build_tech_suffix(
    media_info: Optional[MediaInfo],
    fallback_language: Optional[str] = None,
    fallback_subtitle_language: Optional[str] = None,
) -> str:
    """
    Construit le suffixe technique (Langue VOSTFR Codec Résolution).

    Args:
        media_info: Informations techniques du fichier.
        fallback_language: Code langue de fallback (depuis guessit)
                          si mediainfo ne détecte pas de langue.
        fallback_subtitle_language: Code langue des sous-titres (depuis guessit).
                                   Si "FR" et audio non français → ajoute "VOSTFR".

    Returns:
        Suffixe technique ou chaîne vide si pas d'infos.
    """
    parts: list[str] = []

    # Langue(s) audio - avec fallback si mediainfo n'a rien
    audio_lang_str = ""
    if media_info and media_info.audio_languages:
        lang_codes = tuple(lang.code for lang in media_info.audio_languages)
        audio_lang_str = format_language_code(lang_codes)
        if audio_lang_str:
            parts.append(audio_lang_str)
    elif fallback_language:
        # Fallback sur la langue du nom de fichier (guessit)
        # Garder la casse d'origine (ex: "Multi" pas "MULTI")
        audio_lang_str = (
            fallback_language
            if fallback_language == "Multi"
            else fallback_language.upper()
        )
        parts.append(audio_lang_str)

    # VOSTFR : sous-titres FR avec audio non français et non Multi
    if fallback_subtitle_language and fallback_subtitle_language.upper() == "FR":
        if audio_lang_str.upper() not in ("FR", "MULTI"):
            parts.append("VOSTFR")

    # Codec vidéo
    if media_info and media_info.video_codec:
        parts.append(media_info.video_codec.name)

    # Résolution
    if media_info and media_info.resolution:
        parts.append(media_info.resolution.label)

    if not parts:
        return ""

    return " ".join(parts)


def title_has_part_indicator(title: str) -> bool:
    """
    Detecte si un titre contient deja une indication de partie/volume.

    Utilise pour distinguer les vrais films multi-parties TMDB
    (Kill Bill: Volume 2, Nymphomaniac: Vol. II) des films decoupes
    par le rippeur (titre TMDB nu, sans indication).

    Args:
        title: Titre du film (typiquement le titre TMDB).

    Returns:
        True si le titre contient une indication de partie.
    """
    if not title:
        return False
    import re

    # Patterns detectes : Part/Partie/Volume/Vol suivi d'un chiffre ou romain
    patterns = [
        r"\bPart(?:ie)?\s+\d+",
        r"\bPart(?:ie)?\b",  # "Deuxième Partie" sans chiffre
        r"\bVol(?:ume)?\.?\s*(?:\d+|[IVX]+)\b",
        r"\d+(?:ère|ème|e)\s+partie",  # "2ème partie"
    ]
    for pattern in patterns:
        if re.search(pattern, title, re.IGNORECASE):
            return True
    return False


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """Tronque une chaîne pour que son encodage UTF-8 ne dépasse pas max_bytes."""
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip(" -")


_MAX_FILENAME_BYTES = 255


def generate_movie_filename(
    movie: Movie,
    media_info: Optional[MediaInfo],
    extension: str,
    fallback_language: Optional[str] = None,
    fallback_subtitle_language: Optional[str] = None,
    part: Optional[int] = None,
) -> str:
    """
    Génère le nom de fichier standardisé pour un film.

    Format : Titre (Année) [Partie N] Langue [VOSTFR] Codec Résolution.ext

    Chaque élément est omis s'il est absent.
    Respecte la limite POSIX de 255 octets UTF-8.
    """
    title = sanitize_for_filesystem(movie.title)
    tail_parts: list[str] = []

    if movie.year:
        tail_parts.append(f"({movie.year})")
    if part is not None:
        tail_parts.append(f"Partie {part}")

    tech_suffix = _build_tech_suffix(
        media_info, fallback_language, fallback_subtitle_language
    )
    if tech_suffix:
        tail_parts.append(tech_suffix)

    tail = (" " + " ".join(tail_parts)) if tail_parts else ""
    budget = (
        _MAX_FILENAME_BYTES - len(tail.encode("utf-8")) - len(extension.encode("utf-8"))
    )
    title = _truncate_utf8(title, budget)

    return f"{title}{tail}{extension}"


def generate_series_filename(
    series: Series,
    episode: Episode,
    media_info: Optional[MediaInfo],
    extension: str,
    fallback_language: Optional[str] = None,
    fallback_subtitle_language: Optional[str] = None,
    part: Optional[int] = None,
) -> str:
    """
    Génère le nom de fichier standardisé pour un épisode de série.

    Format : Titre (Année) - SxxExx [Partie N] - TitreEpisode - Langue [VOSTFR] Codec Résolution.ext

    Les éléments absents (année, titre d'épisode) sont omis.
    Respecte la limite POSIX de 255 octets UTF-8 (tronque le titre d'épisode d'abord).
    """
    title = sanitize_for_filesystem(series.title)
    year_str = f" ({series.year})" if series.year else ""
    episode_code = f"S{episode.season_number:02d}E{episode.episode_number:02d}"
    if episode.episode_end and episode.episode_end > episode.episode_number:
        episode_code += f"-E{episode.episode_end:02d}"
    part_str = f" Partie {part}" if part is not None else ""

    episode_title = sanitize_for_filesystem(episode.title) if episode.title else ""
    tech_suffix = _build_tech_suffix(
        media_info, fallback_language, fallback_subtitle_language
    )
    tech_part = f" - {tech_suffix}" if tech_suffix else ""

    def _assemble(s_title: str, ep_title: str) -> str:
        ep_part = f" - {ep_title}" if ep_title else ""
        return f"{s_title}{year_str} - {episode_code}{part_str}{ep_part}{tech_part}{extension}"

    candidate = _assemble(title, episode_title)
    if len(candidate.encode("utf-8")) <= _MAX_FILENAME_BYTES:
        return candidate

    # 1. Tronquer d'abord le titre d'épisode pour préserver titre série + SxxExx + tech
    if episode_title:
        fixed_no_ep = _assemble(title, "")
        ep_budget = _MAX_FILENAME_BYTES - len(fixed_no_ep.encode("utf-8")) - len(b" - ")
        if ep_budget >= 8:
            episode_title = _truncate_utf8(episode_title, ep_budget)
        else:
            episode_title = ""
        candidate = _assemble(title, episode_title)
        if len(candidate.encode("utf-8")) <= _MAX_FILENAME_BYTES:
            return candidate

    # 2. Si toujours trop long, tronquer aussi le titre de la série
    fixed_no_title = _assemble("", episode_title)
    title_budget = _MAX_FILENAME_BYTES - len(fixed_no_title.encode("utf-8"))
    title = _truncate_utf8(title, title_budget)
    return _assemble(title, episode_title)


class RenamerService:
    """
    Service de renommage des fichiers médias.

    Fournit les méthodes de haut niveau pour générer les noms
    de fichiers standardisés pour films et séries.

    Ce service est sans état et peut être utilisé comme singleton.
    """

    def generate_movie_filename(
        self,
        movie: Movie,
        media_info: Optional[MediaInfo],
        extension: str,
        fallback_language: Optional[str] = None,
        fallback_subtitle_language: Optional[str] = None,
        part: Optional[int] = None,
    ) -> str:
        """
        Génère le nom de fichier pour un film.

        Voir generate_movie_filename() pour les détails.
        """
        return generate_movie_filename(
            movie,
            media_info,
            extension,
            fallback_language,
            fallback_subtitle_language,
            part,
        )

    def generate_series_filename(
        self,
        series: Series,
        episode: Episode,
        media_info: Optional[MediaInfo],
        extension: str,
        fallback_language: Optional[str] = None,
        fallback_subtitle_language: Optional[str] = None,
        part: Optional[int] = None,
    ) -> str:
        """
        Génère le nom de fichier pour un épisode de série.

        Voir generate_series_filename() pour les détails.
        """
        return generate_series_filename(
            series,
            episode,
            media_info,
            extension,
            fallback_language,
            fallback_subtitle_language,
            part,
        )
