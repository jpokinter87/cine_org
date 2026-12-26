"""P7 — M7 & M8 : `_is_shared` avec mononyme rival + titres numériques (`1984.mkv`).

1. `_is_shared` (`src/services/credits_analyzer.py:210-217`) ne filtre pas les
   noms rivaux courts/mononymes : un rival ayant `"Lee"` dans son casting exclut
   `"Christopher Lee"` comme nom « partagé ».
2. `verify_by_credits` (`src/services/credits_analyzer.py:605`) lit le titre via
   `str(guessit(path.name).get("title", ""))` : pour `1984.mkv`, `guessit` ne
   renvoie pas de clé `title`, donnant `title=""` -> similarité 0 -> `by_year`
   échoue systématiquement sur les films au titre purement numérique.
Un échec = acteur exclu par mononyme rival ou film « 1984 » non reconnu par copyright.
"""

import asyncio
from pathlib import Path

from src.core.ports.api_clients import SearchResult
from src.services.credits_analyzer import _is_shared, verify_by_credits


def test_is_shared_ignores_single_word_rival_mononym():
    shared = _is_shared("Christopher Lee", ["Lee"])
    print('_is_shared("Christopher Lee", ["Lee"]) ->', shared)
    assert shared is False, (
        "un mononyme rival 'Lee' ne doit pas masquer 'Christopher Lee'"
    )


def test_verify_by_credits_handles_numeric_title_1984(tmp_path: Path):
    video = tmp_path / "1984.mkv"
    video.write_bytes(b"x")

    candidates = [
        SearchResult(id="1", title="1984", year=1956, score=95.0, source="tmdb"),
        SearchResult(id="2", title="1984", year=1984, score=95.0, source="tmdb"),
    ]

    class _FakeReader:
        async def read(self, path, zone, lines):
            if zone == "last_minute":
                lines.append("© 1984 VIRGIN FILMS")

    async def _no_cast(_source, _id):
        return ()

    verdict = asyncio.run(
        verify_by_credits(
            video,
            candidates,
            _no_cast,
            is_series=False,
            reader=_FakeReader(),
        )
    )
    rec = verdict.recommended.candidate.result.year if verdict.recommended else None
    print(
        f"verify_by_credits('1984.mkv') -> recommended={rec}, by_year={verdict.by_year}, year={verdict.year}"
    )
    assert rec == 1984, (
        "le film au titre numérique '1984.mkv' n'est pas reconnu via son copyright"
    )
