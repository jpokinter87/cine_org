"""P2 — C2 : explosion combinatoire O(3^N) sans mémoïsation dans solve_split.

Dans `src/services/season_split.py:81-116`, `_search(start, sizes)` n'a aucune
mémoïsation des états `(start, len(sizes))` déjà explorés sans solution.
Sur une saison de formats courts (~7 min, tolérance ±4 min) sans solution valide
en fin de saison, le temps de calcul quadruples tous les 2 épisodes ajoutés
(gel CPU du scan).
Un échec = `solve_split` sur 32 fichiers / 22 épisodes dépasse largement 50 ms
(il devrait être quasi-instantané en O(N^2) avec mémoïsation).
"""

import time

from src.services.season_split import solve_split


def test_solve_split_no_exponential_blowup():
    durations = [5.0] * 31 + [99.0]  # 32 fichiers, dernier hors tolérance
    runtimes = [7.0] * 22  # 22 épisodes officiels de 7 min

    t0 = time.perf_counter()
    solutions = solve_split(durations, runtimes)
    elapsed = time.perf_counter() - t0
    print(f"solve_split(32 fichiers, 22 épisodes) -> {solutions} en {elapsed:.3f}s")

    assert solutions == []
    assert elapsed < 0.05, f"explosion combinatoire détectée : {elapsed:.3f}s (> 0.05s)"
