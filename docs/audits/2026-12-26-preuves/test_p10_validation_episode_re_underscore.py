"""P10 — m11 (régression de m6 / 38192a0) : `_EPISODE_RE` rejette les noms avec `_`.

Dans `src/web/routes/validation.py:74-76`, `_EPISODE_RE` utilise `\\b` devant `S`
et devant le numéro de saison `1x01`. Or `_` est un caractère de mot (`\\w`) en
regex Python : `\\b` ne matche jamais après `_`.
Conséquence : `Show_S01E01.mkv` (qui était reconnu avant `38192a0`) et
`Show_1x01.mkv` renvoient désormais `False` dans `_is_series([], filename)`.
Un échec = un épisode séparé par `_` n'est plus reconnu comme série.
"""

import pytest

from src.web.routes.validation import _is_series


@pytest.mark.parametrize(
    "filename",
    [
        "Show_S01E01.mkv",
        "Show_S01E01_1080p.mkv",
        "Show_1x01.mkv",
    ],
)
def test_is_series_recognizes_underscore_episode_names(filename: str):
    detected = _is_series([], filename)
    print(f"_is_series([], {filename!r}) -> {detected}")
    assert detected is True, f"{filename!r} n'est plus reconnu comme épisode de série"
