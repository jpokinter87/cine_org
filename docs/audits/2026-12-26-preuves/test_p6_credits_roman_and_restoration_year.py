"""P6 — M2 : faux positifs romains et court-circuit `by_year` dans credits_analyzer.

1. `_ROMAN_RE` (`src/services/credits_analyzer.py:43`) accepte des sigles/mots
   non romains (`MIMI` -> 2000, `MVM` -> 1995, `MIM` -> 1999, `MXM` -> 1990) et
   `max(copyright_years(lines))` les préfère à la vraie année du film.
2. Un copyright de restauration/distribution récent en `last_minute`
   (`RESTORATION © 2011 STUDIOCANAL`) provoque `by_year=True` -> `is_strong=True`,
   arrêtant `verify_by_credits` avant la lecture du casting et désignant le remake.
Un échec = fausse année romaine extraite ou remake désigné par un carton de restauration.
"""

import pytest

from src.core.ports.api_clients import SearchResult
from src.services.credits_analyzer import (
    CreditsCandidate,
    copyright_years,
    decide_movie,
)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("© 1978 MIMI PRODUCTIONS", [1978]),
        ("COPYRIGHT MVM ENTERTAINMENT 1985", [1985]),
        ("© 1982 MXM MUSIC", [1982]),
    ],
)
def test_copyright_years_rejects_non_canonical_roman_words(
    line: str, expected: list[int]
):
    found = copyright_years([line])
    print(f"copyright_years({line!r}) -> {found}")
    assert found == expected, f"faux positif romain dans {line!r} : {found}"


def test_restoration_copyright_in_last_minute_does_not_short_circuit():
    old_film = CreditsCandidate(
        SearchResult(id="1", title="The Thing", year=1982, score=95.0, source="tmdb"),
        ("Kurt Russell", "Keith David"),
    )
    remake = CreditsCandidate(
        SearchResult(id="2", title="The Thing", year=2011, score=95.0, source="tmdb"),
        ("Mary Elizabeth Winstead", "Joel Edgerton"),
    )

    verdict = decide_movie(
        [old_film, remake],
        ["RESTORATION © 2011 STUDIOCANAL"],
        "The Thing",
    )
    rec_year = (
        verdict.recommended.candidate.result.year if verdict.recommended else None
    )
    print(
        f"decide_movie(restoration 2011) -> recommended={rec_year}, "
        f"by_year={verdict.by_year}, is_strong={verdict.is_strong}"
    )
    assert not (verdict.by_year and verdict.is_strong and rec_year == 2011), (
        "un carton de restauration 2011 court-circuite l'analyse sans lire le casting"
    )
