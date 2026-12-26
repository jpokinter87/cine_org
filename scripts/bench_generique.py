"""
Banc d'essai de la vérification par le générique, en lecture seule.

Films : homonymes de la bibliothèque, comparés entre eux.
Séries : le candidat est comparé aux séries homonymes trouvées sur TVDB, avec
un seul épisode puis avec le cumul.

La fiche en base sert de bonne réponse ; un désaccord s'examine à la main.

Usage : uv run python scripts/bench_generique.py films|series [décalage] [pas]
(décalage et pas partagent le travail entre plusieurs processus)
"""

import asyncio
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path

from guessit import guessit

from src.container import Container
from src.core.ports.api_clients import SearchResult
from src.services import credits_analyzer as ca

NB_SERIES = 10


def _connect(container: Container) -> sqlite3.Connection:
    url = str(container.config().database_url)
    return sqlite3.connect(f"file:{url.removeprefix('sqlite:///')}?mode=ro", uri=True)


def _report(label: str, expected: str, verdict: ca.CreditsVerdict, start: float) -> str:
    """Affiche une ligne et rend le statut : ok, rien ou ERREUR."""
    if verdict.recommended is None:
        status = "rien"
    elif verdict.recommended.candidate.result.id == expected:
        status = "ok"
    else:
        status = "ERREUR"
    counts = " ".join(
        f"{e.candidate.result.year}:{len(e.exclusive)}/{len(e.candidate.names)}"
        for e in verdict.evidences
    )
    print(
        f"{status:6} {label[:46]:46} {counts} fichiers={verdict.files_read} "
        f"{time.time() - start:.0f}s ©{verdict.year} "
        f"{'par année' if verdict.by_year else verdict.reason}",
        flush=True,
    )
    return status


async def bench_films(container: Container, offset: int, step: int) -> list[str]:
    groups = defaultdict(list)
    query = (
        "select title, year, tmdb_id, file_path, original_title from movies "
        "where tmdb_id is not null and file_path is not null order by title, year"
    )
    for title, year, tmdb_id, path, original in _connect(container).execute(query):
        groups[title.lower()].append((title, year, str(tmdb_id), Path(path), original))
    cases = []
    for movies in groups.values():
        if len({m[2] for m in movies}) < 2:
            continue
        results = [
            SearchResult(m[2], m[0], m[4], m[1], score=100, source="tmdb")
            for m in {m[2]: m for m in movies}.values()
        ]
        cases += [(m, results) for m in movies if m[3].exists()]

    statuses = []
    names = container.validation_service().get_credit_names
    for (title, year, tmdb_id, path, _), results in cases[offset::step]:
        start = time.time()
        verdict = await ca.verify_by_credits(path, results, names)
        statuses.append(_report(f"{title} ({year})", tmdb_id, verdict, start))
    return statuses


async def bench_series(container: Container, offset: int, step: int) -> list[str]:
    query = (
        "select s.title, s.year, s.tvdb_id, min(e.file_path) from episodes e "
        "join series s on s.id = e.series_id "
        "where s.tvdb_id is not null and e.file_path is not null "
        "group by s.id, e.season_number having count(*) >= 3 order by s.id * 7919 % 1000"
    )
    cases, seen = [], set()
    for title, year, tvdb_id, path in _connect(container).execute(query):
        file = Path(path)
        if tvdb_id in seen or not file.exists() or len(ca.sibling_episodes(file)) < 2:
            continue
        seen.add(tvdb_id)
        cases.append((title, year, str(tvdb_id), file))
        if len(cases) == NB_SERIES:
            break

    statuses = []
    names = container.validation_service().get_credit_names
    for title, year, tvdb_id, path in cases[offset::step]:
        results = [SearchResult(id=tvdb_id, title=title, year=year, source="tvdb")]
        found = await container.tvdb_client().search(title)
        results += [r for r in found if r.id != tvdb_id][:4]
        # Scores réels : ils comptent quand un candidat n'a pas de casting
        parsed = str(guessit(path.name).get("title", title))
        results = container.matcher_service().score_results(
            results, parsed, is_series=True
        )
        for cumul in (False, True):
            start = time.time()
            verdict = await ca.verify_by_credits(path, results, names, is_series=cumul)
            label = f"{'cumul ' if cumul else 'seul  '}{title}"
            statuses.append(_report(label, tvdb_id, verdict, start))
    return statuses


async def main() -> None:
    kind = sys.argv[1]
    offset, step = (int(a) for a in (sys.argv[2:4] or ("0", "1")))
    bench = {"films": bench_films, "series": bench_series}[kind]
    statuses = await bench(Container(), offset, step)
    print({s: statuses.count(s) for s in ("ok", "rien", "ERREUR")})


if __name__ == "__main__":
    asyncio.run(main())
