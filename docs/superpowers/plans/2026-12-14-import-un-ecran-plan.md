# Import en un écran — plan (PR 1 garde-fou, PR 2 étape A)

Spec : `docs/superpowers/specs/2026-12-14-import-un-ecran-design.md` · Branche :
`feat/import-un-ecran` (worktree `../cine_org-import-un-ecran`). L'étape B aura son propre
plan après validation des maquettes.

Boucle : `uv sync --extra dev && uv run --extra dev pytest <fichiers>` ; ruff limité aux
fichiers modifiés. Une PR par partie, `cz bump` à chaque PR.

## PR 1 — Garde-fou des téléchargements inachevés

1. **Port torrent : progression par fichier** — TDD
   - `TorrentInfo` : ajouter `file_progress: tuple[float, ...]` (parallèle à `files`, défaut
     `()` pour ne pas casser la purge).
   - `DelugeTorrentClient.list_torrents` : demander aussi `file_progress`.
   → vérifier : test adaptateur avec RPC simulé (progression lue, chemins « Séries »).

2. **Sondage du contenu** (`src/services/download_guard.py`, fonction pure) — TDD
   - `probe_file(path, samples=64, block=64 Kio) -> (ratio_nuls, entete_ok)`.
   - Tests sur `tmp_path` : fichier complet (aléatoire, en-tête EBML) → passe ; fichier
     préalloué (zéros, en-tête présent) → ratio ≈ 1 ; fichier < samples × block → lecture
     intégrale par blocs ; `.mp4` → pas de contrôle d'en-tête.

3. **`DownloadGuard`** (même module) — TDD avec faux `ITorrentClient`
   - Construit une fois par scan : index `chemin normalisé → progression` (un appel RPC ;
     `TorrentClientUnavailable` ou client absent → index vide + repli sondage).
   - `check(path) -> str | None` (None = complet, sinon motif lisible).
   - Cas : Deluge 63 % → « Deluge : 63 % » ; Deluge 100 % → complet sans sondage ; hors
     torrent → sondage (> 5 % nuls → « 41 % de blocs vides », en-tête absent → « en-tête MKV
     absent ») ; Deluge injoignable → sondage.

4. **Scanner** — TDD
   - `ScannerService` reçoit un `DownloadGuard` optionnel (fabriqué par le container avec
     `torrent_client`) ; `scan_downloads` / `scan_undersized_files` écartent les fichiers
     inachevés et les accumulent dans `scanner.incomplete_files: list[(Path, motif)]`.
   → vérifier : test scanner avec garde simulé ; tests scanner existants inchangés.

5. **Affichage**
   - Web : `WorkflowProgress.incomplete_files` + bloc « En cours de téléchargement (N) » dans
     `workflow/_results.html` (nom + motif).
   - CLI : `scan_step.py` affiche la même liste.
   → vérifier : test de route workflow (bloc présent) ; essai réel `--dry-run` contre le
     `deluged` local depuis le worktree.

6. **README** (section workflow / dépannage), ruff, pytest ciblé + suite scanner/workflow,
   commit `feat(scan): écarter les téléchargements inachevés`, `cz bump`, PR.

## PR 2 — Étape A : fiches créées après le déplacement

7. **Test de non-régression d'abord** : `build_transfers_batch` sur base `:memory:` → aucune
   ligne `movies` / `series` / `episodes` créée (échoue aujourd'hui).

8. **`build_transfers_batch` en lecture seule**
   - Retirer `dry_run` et les `save` ; le dict de transfert porte `movie` ou
     `series` + `episode` (entités) ; `movie_part_number` inchangé.
   - Adapter les appelants (`transfer.py` /prepare, `transfer_step.py`, `validate_commands.py`)
     et les tests existants du batch_builder.

9. **`persist_transferred(session_factory, transfer, destination, symlink) -> erreur|None`**
   (`src/services/transfer_persistence.py`) — TDD sur base `:memory:`
   - Film : upsert par `tmdb_id` + chemins ; partie non primaire → fiche retrouvée par
     `tmdb_id` + `MoviePart`.
   - Série : upsert série puis épisode (série + saison + numéro, réutilise l'id existant) +
     chemins ; renvoie l'id série pour la complétude.
   - Exception → message renvoyé (jamais levée) ; le déplacement n'est pas touché.

10. **Branchement** : `_run_web_transfer`, `TransferStepMixin._update_file_paths` et
    `validate` CLI appellent `persist_transferred` ; suppression des deux `_update_db_paths` et
    de `_discard_prepared_records` (le renvoi retire seulement l'élément du batch) ; compte
    rendu web/CLI : ligne « transféré, fiche non créée » ; complétude sur les ids renvoyés.

11. **Vérification finale** : pytest complet, ruff sur les fichiers modifiés, essai réel en
    dry-run (préparation puis abandon → aucune fiche), README, commit
    `refactor(transfer): créer les fiches après le déplacement`, `cz bump`, PR.

## Risques

- **Chemins Deluge vs CineOrg** (accents, montage NAS) : normaliser ; si l'index Deluge ne
  reconnaît aucun fichier scanné, le repli sondage couvre quand même.
- **Coût du sondage sur NAS** : ~2 s par nouveau fichier hors Deluge ; borné aux `nlink == 1`.
- **Faux positif du sondage** (fichier légitime très creux) : seuil 5 % très au-dessus d'un MKV
  réel ; le motif affiché permet à l'utilisateur de comprendre et d'agir.
- **Étape A, sessions** : l'enregistrement se fait après le déplacement, hors de la boucle de
  préparation ; une session par lot de persistance pour ménager le pool SQLite.
- **Prod servie à chaud** : tout se fait dans le worktree ; livraison = merge, `git pull` +
  `uv sync` dans le checkout principal, puis restart par l'utilisateur.
