# Versions multiples d'un film — plan (2026-12-16)

Spec : `docs/superpowers/specs/2026-12-16-versions-multiples-design.md`.

1. Modèle `MovieVersionModel` (table créée par `create_all`) → test modèle.
2. `score_video_file(path)` dans `duplicate_detector` (nom de fichier + mediainfo,
   réutilise `_score_file_info`) → test.
3. Service `src/services/movie_versions.py` : `attach_version`, `promote_version`
   (permutation fiche ↔ version), `ensure_best_primary`, `retire_version`
   (→ `storage/.trash`) → tests sur SQLite mémoire + `tmp_path`.
4. Transfert : `persist_transferred` gère `transfer["movie_version"]` ; route web
   `keep_both` pour un film = pas de sandbox + drapeau → tests.
5. Web : `detail.py` charge les versions ; bloc « Versions » dans `movie_detail.html` ;
   routes `movie-versions/{id}/play` et stream ; badge vignette (`browse.py`,
   `_grid.html`) → tests web.
6. Suppression / corbeille / audit sandbox : cascade + restauration → tests.
7. Renommage : retrait des caractères invisibles → test.
8. CLI `link-movie-version` → test.
9. README, ruff ciblé, pytest ciblé, bump, PR.
10. Exploitation (après accord) : sauvegarde DB, application des choix du recensement,
    renommage Zoe / On s'attache….
