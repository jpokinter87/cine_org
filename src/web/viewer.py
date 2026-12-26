"""Gestion du profil spectateur actif (cookie HTTP léger sans mot de passe)."""

from __future__ import annotations

from typing import Any

from src.config import Settings

VIEWER_COOKIE_NAME = "cineorg_viewer"
VIEWER_COOKIE_MAX_AGE = 60 * 60 * 24 * 365  # 1 an


def get_viewer_profiles() -> list[str]:
    """Retourne la liste des profils spectateurs configurés pour le foyer."""
    return Settings().viewer_profiles_list


def get_default_viewer() -> str:
    """Retourne le profil spectateur par défaut (premier de la liste)."""
    return Settings().default_viewer_profile


def get_current_viewer(request: Any = None) -> str:
    """Résout le profil spectateur courant depuis le cookie HTTP.

    Valide toujours la valeur contre ``Settings().viewer_profiles_list`` et
    se replie sur le profil par défaut si le cookie est absent ou invalide.
    Accepte ``request=None`` (ex. rendu de template dans les tests unitaires).
    """
    profiles = get_viewer_profiles()
    if request is None:
        return profiles[0]
    cookies = getattr(request, "cookies", None) or {}
    raw = cookies.get(VIEWER_COOKIE_NAME)
    if raw and raw in profiles:
        return raw
    return profiles[0]
