# Audit de code — CineOrg (corrections « audit croisé » lots 1 à 3)

| Champ | Valeur |
|---|---|
| Auteur du code | Gemini (IA A) — commits `1a6bcd4`, `db77d3d`, `ac9f5cc`, `d70ac8e` (plan `5210068`) |
| Auditeur | Claude Opus 5.5 (`claude-opus-5-5`), IA B |
| Date | 2026-12-04 |
| Dépôt / SHA audité | `/home/jp/PythonProject/cine_org` @ `7f41fb7` (base de comparaison : `1a5214d`) |
| Périmètre | Diff `1a5214d..7f41fb7` : 78 fichiers, +2644/−730 (66 fichiers Python, 7 templates, `mpv_watcher.ps1`, `.gitignore`), lus intégralement, ainsi que le code appelant nécessaire pour juger chaque changement. — Exclus : le reste du code non modifié (sauf pour remonter un appel) et le rapport d'audit d'origine de Gemini, absent du dépôt (cf. I3). |
| Round | 1 (audit initial) |

## 1. Synthèse exécutive

Les corrections de Gemini apportent de vrais progrès. La suppression du sandbox est désormais *fail-closed*, la purge Deluge vérifie `st_nlink`, le symlink est créé avant le hardlink de seeding, l'écriture du `.env` est atomique et filtre les retours à la ligne, les secrets ne sont plus envoyés au navigateur, et TVDB/TMDB sont mieux protégés contre les réponses `null`. La suite de tests passe (1818 tests, contre 1786 sur la base).

**Cependant, cinq régressions confirmées ont été introduites, dont une critique :**

1. **C1** — Choisir « Remplacer » face à un doublon de film rangé à plat **déplace au sandbox toute la subdivision alphabétique** (tous les films de la lettre) et supprime leur dossier de symlinks. Ce chemin n'existait pas avant le lot 3.
2. **M1** — La normalisation des genres active une hiérarchie qui n'avait jamais servi : **249 films sur 5 898** changent de dossier de genre (par exemple un « Documentaire, Comédie » part en Comédie). Les nouveaux transferts divergent de la bibliothèque existante, et l'analyseur cleanup signalera ces films comme mal placés.
3. **M2/M3** — `PRAGMA foreign_keys=ON` a été activé sans adapter les chemins de suppression. Résultat : la fusion de séries plante (après avoir déjà modifié les symlinks sur disque), et `process --dry-run` **supprime la validation web** qu'il devait protéger, puis lève une `IntegrityError`.

**Recommandation : ne pas redémarrer `cineorg.service` sur ce code avant d'avoir corrigé C1, M2 et M3.** Le service tourne encore avec le code Python du 28/11. En revanche, les templates sont servis à chaud, et le timer `cineorg-purge` exécutera le nouveau code cette nuit à 00:01. La purge elle-même ne présente qu'un défaut mineur (m1), mais elle active les FK et le mode WAL.

| Gravité | Nombre | Dont CONFIRMÉ |
|---|---|---|
| Critique | 1 | 1 |
| Majeur | 4 | 4 |
| Mineur | 3 | 3 |
| Info | 4 | — |

## 2. Méthode et contrôles automatiques

- **Tests** : `uv run --extra dev pytest -q` → **1818 passed** sur HEAD ; **1786 passed** sur la base `1a5214d`, extraite par `git archive` dans un répertoire temporaire.
- **Lint**, limité aux 66 fichiers Python du diff : `ruff check` → 18 erreurs sur HEAD contre 23 sur la base pour les mêmes fichiers. Aucune nouvelle erreur, 5 corrigées.
- **Format** : `ruff format --check` → 29 fichiers à reformater sur HEAD contre 23 sur la base (+6, cf. I2).
- **Base de prod**, ouverte en lecture seule (`file:cineorg.db?mode=ro`) : `PRAGMA foreign_key_check` → **0 violation**. 4 FK sont déclarées (`episodes.series_id`, `movie_parts.movie_id`, `pending_validations.video_file_id`, `movies.local_collection_id`), toutes en `NO ACTION`. `journal_mode` vaut désormais **`wal`**.
- **Reproductions** : chaque Critique/Majeur a un script dans `docs/audits/2026-12-04-preuves/`, sur données temporaires. Aucune action réelle sur storage, video ou Deluge. Sorties brutes : `sorties.txt`.
- **Mesure de M1** : `get_priority_genre` → dossier calculé pour les 5 898 films de la base de prod, avec le code de base puis le code HEAD (`PYTHONPATH` vérifié pour chaque exécution).
- **Limites** : rien n'a été testé dans un navigateur réel (rendu des templates, JS `data-*`) ni contre un vrai Deluge ou un vrai hôte SSH. Le rapport d'audit auquel répond le plan (`~/.gemini/.../audit_croise_cineorg.md`) n'est pas dans le dépôt : je n'ai pas pu vérifier que chaque constat d'origine est couvert.

## 3. Points forts

- **Sandbox fail-closed** (`sandbox_service.py:239-258`) : sans audit, la suppression est refusée. Les dossiers et symlinks sont refusés. Les collisions de noms à l'isolement reçoivent un suffixe.
- **Hardlinks** : `_unlink_entry` bloque si `st_nlink < 2` (`hardlink_service.py:256-269`). Le nettoyage des résidus se limite à une liste blanche d'extensions (les `.part`/`.!qB` sont préservés). Commit par torrent. Le RPC Deluge est fermé dans `finally`.
- **Transferer** : le symlink est créé avant le hardlink de seeding (`transferer.py:258-279`), donc un rollback n'est plus un no-op POSIX. Un fichier régulier n'est plus écrasé à l'emplacement d'un symlink (`transferer.py:404-410`).
- **Config** : `.env` écrit de façon atomique en `0600`, `\r\n\x00` refusés. Les secrets ne sont plus dans le HTML (`config.py:199-202`) et la sauvegarde ignore bien les valeurs `••••` des deux seuls champs secrets.
- **Jellyfin/Partage** : la partie 1 est désormais incluse pour les films multi-parties. La purge `--prune` est annulée en cas d'erreur. Les caractères de contrôle XML sont filtrés.
- **Robustesse API** : `Retry-After` en date HTTP, `null` TMDB, refresh JWT TVDB sur 401, pas de cache 7 jours sur une liste vide. `atomic_move` ne bascule plus sur la copie que pour `EXDEV`.
- **Validation** : `should_auto_validate` compare les vrais deux meilleurs scores (`validation.py:106-121`). L'étape 4 de `auto_validator` n'écrase plus les candidats validés par durée ou épisode.

## 4. Constats

### C1 — « Remplacer » un doublon de film déplace toute la subdivision au sandbox · Critique · CONFIRMÉ
- **Localisation** : `src/services/duplicate_detector.py:311-341` (nouveau), consommé par `src/web/routes/transfer.py:742-770` (pré-résolution), `:812-827` (résolution SSE) et `_sandbox_existing` `:342-352`.
- **Constat** : le lot 3 détecte désormais les films rangés à plat (`video/Films/<Genre>/<Lettre>/Titre (Année).mkv`) mais renvoie `existing_dir=directory`, c'est-à-dire le **dossier de subdivision**. Pour un film (`episode_key=None`), `_sandbox_existing` déplace tout le dossier storage correspondant (`shutil.move`) puis supprime tout le dossier de symlinks (`rmtree`). Le garde-fou `_is_subdivision_path` ne bloque pas : un dossier qui contient directement des vidéos est considéré comme « du contenu » (`transfer.py:248-253`).
- **Preuve** : `test_n6_keep_new_sandboxes_whole_subdivision.py`. On place trois films dans `Comédie/D`, on détecte « Dikkenek (2006) », puis on appelle `_sandbox_existing(match.existing_dir, …)` comme le fait le web. Résultat observé : `partis au sandbox : [Dikkenek…, Le Dernier Métro…, Le Dîner de cons…]`, `restés en storage : []`, `symlinks restants : dossier supprimé`. Attendu : seul Dikkenek part au sandbox.
- **Impact** : remplacer **un** film par une meilleure version fait disparaître de la bibliothèque tous les films de la même lettre ou plage (souvent 20 à 50). Les fichiers sont en sandbox, donc récupérables, mais la base pointe vers des chemins absents et les symlinks sont détruits. L'action est silencieuse : seul un log « Sandbox (storage) » la trace. Avant le lot 3, les films à plat n'étaient jamais détectés comme doublons, donc ce chemin était inatteignable.
- **Correctif recommandé** : pour les films à plat, renvoyer `existing_dir` = le **fichier** (symlink) et faire traiter ce cas par `_sandbox_existing` (déplacer uniquement la cible résolue et supprimer uniquement ce symlink). Dans `_sandbox_existing`, refuser tout `storage_path` qui contient plus d'un fichier vidéo quand `episode_key` est absent.
- **Test de non-régression** : le script N6 (seul le doublon part au sandbox, les voisins restent).

### M1 — Reclassement silencieux de 249 films (genre prioritaire) · Majeur · CONFIRMÉ
- **Localisation** : `src/services/organizer.py:123-158`, combiné à `GENRE_HIERARCHY` (`src/utils/constants.py:55-75`), qui contient `Comedie`, `Mystere` et `Telefilm` **sans accent**.
- **Constat** : TMDB renvoie `Comédie`, `Mystère`, `Familial`. Avant le lot 3, ces genres ne matchaient jamais la hiérarchie. Le classement réel de la bibliothèque s'est donc construit sans eux. En normalisant les accents, le lot 3 active leur rang théorique (`Comedie` passe avant `Drame`, `Crime`, `Thriller`, `Documentaire`, etc.). La règle « genre protégé » attrape en plus `Mystère`, ce qui fait partir en Thriller un film « Comédie + Drame + Mystère ».
- **Preuve** : `n5_genre_folder_shift.py`, rejoué sur les 5 898 films de la base de prod. **249 films changent de dossier** : 117 Comédie dramatique → Comédie, 61 Policier → Comédie, 23 Thriller → Comédie, 17 Comédie dramatique → Films pour enfants, 3 Documentaire → Comédie, etc. Exemple : `('Documentaire', 'Comédie')`, Documentaire → **Comédie**.
- **Impact** : (a) les nouveaux films sont rangés différemment des films existants, en storage comme en video (`batch_builder.py:901-906`) ; (b) l'analyseur cleanup (`analyzers.py:215`) recalcule la destination attendue, donc il signalera environ 249 films comme « mal placés » et proposera de les déplacer ; (c) des classements discutables apparaissent (un documentaire en Comédie). Le plan approuvé parlait de « normalisation accents/casse », pas d'un changement de classement de 4 % de la bibliothèque.
- **Correctif recommandé** : décider explicitement de la hiérarchie voulue (c'est un choix métier, à trancher par l'utilisateur). À défaut, revenir au comportement observé (matcher seulement les libellés exacts de la hiérarchie) et ne garder que l'alias `familial → famille` si on le veut vraiment, après mesure.
- **Test de non-régression** : test paramétré sur des combinaisons réelles (`Documentaire+Comédie`, `Comédie+Crime`, `Comédie+Drame+Mystère`) avec le dossier attendu figé, plus un garde-fou « nombre de films reclassés = 0 » sur un échantillon fixe.

### M2 — FK activées sans adapter les chemins de suppression : la fusion de séries plante après avoir modifié le disque · Majeur · CONFIRMÉ
- **Localisation** : `src/infrastructure/persistence/database.py:58-69` (`PRAGMA foreign_keys=ON`), `src/services/series_merge.py:168-196` (nouvelle `_detect_conflicts`), `:340-381` ; aussi `src/web/routes/duplicates.py:266`, `src/web/routes/maintenance.py:1257`.
- **Constat** : les modèles n'ont ni `relationship()` ni `ON DELETE CASCADE`. L'unité de travail SQLAlchemy ne sait donc pas ordonner parent et enfants : supprimer une partie puis son film **dans le même flush** viole la FK (`n2b_uow_fk_probe.py` : `delete part+movie: IntegrityError`). En parallèle, la nouvelle `_detect_conflicts` n'autorise qu'un conflit par épisode du récipiendaire (`matched_recipient_ids`). Une 2e copie absorbée du même épisode n'est alors ni en conflit ni rattachée : sa clé est dans `conflict_by_key` (`:343, 356-360`), elle reste sur la fiche absorbée, et `session.delete(absorbed)` viole la FK.
- **Preuve** : `test_n3_merge_duplicate_episode.py` (récipiendaire S01E01, absorbée S01E01 ×2). Sur HEAD : `sqlite3.IntegrityError: FOREIGN KEY constraint failed`. Sur la base `1a5214d` : `1 passed`.
- **Impact** : la fusion échoue sur les séries contenant des doublons d'épisodes, alors que c'est précisément le cas d'usage de la fusion. Or `_resolve_conflicts` et `_regenerate_for_episode` ont déjà supprimé ou recréé des symlinks avant le `commit` (`series_merge.py:324-327, 372-376`) : la base est annulée mais pas le disque, d'où une désynchronisation symlinks/base. Même mécanisme, plausible mais non rejoué de bout en bout : la suppression d'un doublon de film qui a des parties (`duplicates.py:266`, aucune suppression des `MoviePartModel`) et la purge des `VideoFile` fantômes référencés par une validation en cours (`maintenance.py:1257`) échouent désormais en 500.
- **Correctif recommandé** : (1) dans `_detect_conflicts`, rattacher **chaque** épisode absorbé soit à un conflit, soit à la liste des épisodes à rattacher (ne pas filtrer par `conflict_by_key` en étape 3, mais par l'ensemble des ids absorbés réellement traités) ; (2) supprimer explicitement les enfants avec un `flush()` avant le parent, partout où un parent est supprimé ; (3) faire les opérations disque **après** le commit, ou les compenser en cas d'échec.
- **Test de non-régression** : le script N3, plus « suppression d'un doublon film avec parties » via `duplicates.py`.

### M3 — `process --dry-run` supprime la validation web qu'il devait protéger, puis plante · Majeur · CONFIRMÉ
- **Localisation** : `src/services/workflow/workflow_service.py:105-109, 139-142`, `src/services/workflow/matching_step.py:80-85`, `src/services/workflow/transfer_step.py:247-254`.
- **Constat** : le lot 2 saute `_cleanup_orphans` en dry-run « pour ne pas détruire les validations en attente de l'interface Web ». Mais le matching réutilise le `VideoFile` existant (`save()` par chemin) et l'ajoute à `created_video_file_ids`. `_cleanup_dry_run` supprime alors la **première** `PendingValidation` de ce fichier, c'est-à-dire celle du web, puis tente de supprimer le `VideoFile` encore référencé par la validation créée pendant le dry-run, ce qui lève une `IntegrityError` (FK). L'exception survient dans `finally` : elle remplace le `WorkflowResult` et remonte jusqu'à la CLI.
- **Preuve** : `test_n4_dryrun_touches_web_queue.py`, qui rejoue exactement la séquence matching → `_cleanup_dry_run`. Sortie : `réutilisation du VideoFile : True`, `exception cleanup : IntegrityError`, `pending restants : [2] — pending web id : 1`.
- **Impact** : un `process --dry-run` lancé pendant qu'une file de validation web existe détruit la validation en cours (choix de candidat perdu) et laisse à la place une entrée parasite sans candidats. L'objectif annoncé par le correctif n'est donc pas atteint, et le problème est aggravé par le crash.
- **Correctif recommandé** : en dry-run, ne rien persister du tout (faire le matching en mémoire), ou n'ajouter à `created_video_file_ids` que les `VideoFile` réellement **insérés** ; supprimer les validations par **id** de celles créées, jamais via `get_by_video_file_id(...).first()`.
- **Test de non-régression** : le script N4 (la validation web survit, aucune exception).

### M4 — Lecture SSH : `shlex.quote(cmd)` casse les commandes à arguments (profil réel « Xubuntu ») · Majeur · CONFIRMÉ
- **Localisation** : `src/web/routes/library/player.py:140-141`.
- **Constat** : la commande du profil est entièrement citée comme un seul mot. Or un profil réel de `player_profiles.json` a `"command": "env DISPLAY=:0 mpv"`.
- **Preuve** : `test_n2_ssh_command_quote.py`. `remote_cmd = 'env DISPLAY=:0 echo' -- '/media/Films/L'"'"'Été (2020).mkv'`, et l'exécution via `sh -c` donne `rc = 127`, `env DISPLAY=:0 echo: not found`.
- **Impact** : le bouton « Visionner » ne fonctionne plus pour ce profil distant dès le prochain redémarrage du service. L'erreur s'affiche bien (`returncode != 0`), donc ce n'est pas silencieux.
- **Correctif recommandé** : `" ".join(shlex.quote(a) for a in shlex.split(cmd))`, puis ` -- ` et le chemin cité. Le chemin est alors toujours échappé et les arguments restent séparés.
- **Test de non-régression** : le script N2 (`rc == 0`), plus un cas avec `$(id)` dans le nom de fichier.

### m1 — Purge Deluge en cross-seed : double comptage · Mineur · CONFIRMÉ
- **Localisation** : `src/services/hardlink_service.py:186-222`.
- **Constat** : avec deux torrents qui partagent le même fichier (cross-seed), la même entrée `HardlinkModel` est comptée et listée deux fois. La base, elle, est correctement nettoyée.
- **Preuve** : `test_n1_crossseed_purge.py` → `purged=2`, `freed_paths` contient deux fois le même chemin.
- **Impact** : statistiques et rapport de purge faux, sans perte de données.
- **Correctif** : dédupliquer les `entries` déjà traitées par id entre torrents. **Test** : le script N1.

### m2 — Audit sandbox : titres contenant « partie N » / « Part N » vus comme parties de film · Mineur · CONFIRMÉ
- **Localisation** : `src/services/sandbox_audit.py:202-214`.
- **Constat** : `_extract_movie_part` renvoie 2 pour `Hunger Games - La Révolte, partie 2 (2015)…` et pour `Harry Potter and the Deathly Hallows Part 2 (2011)…` (sortie vérifiée). La fiche de la bibliothèque est en partie 1, donc le fichier est déclaré `MISSING`.
- **Impact** : faux négatif sûr (suppression refusée alors qu'un remplaçant existe), donc gêne, pas de perte.
- **Correctif** : ne chercher le marqueur de partie qu'**après** `(Année)`, ce qui correspond au format canonique `Titre (Année) Partie N`. **Test** : les deux noms ci-dessus sont `REPLACED`.

### m3 — Base de prod basculée en WAL : les sauvegardes par `cp` deviennent incomplètes · Mineur · CONFIRMÉ
- **Localisation** : `src/infrastructure/persistence/database.py:61-63`.
- **Constat** : `PRAGMA journal_mode` vaut désormais `wal` sur la base de prod (fichiers `-wal`/`-shm` créés le 04/12 à 22:21). Les sauvegardes du dépôt (`cineorg.db.bak-*`) sont des copies du seul `.db`. En WAL, les dernières transactions vivent dans `-wal` jusqu'au checkpoint.
- **Impact** : une sauvegarde faite par `cp cineorg.db` peut omettre des écritures récentes. Le `.gitignore` a été mis à jour, mais pas la procédure de sauvegarde.
- **Correctif** : sauvegarder via `sqlite3 cineorg.db ".backup …"` ou `VACUUM INTO`, et le documenter dans le README (section Dépannage).

### I1 — Plan partiellement exécuté sous des commits « lot N » complets · Info
Les points suivants du plan `5210068` ne figurent pas dans le diff :
- échappement XSS de `transfer/_progress.html`, `maintenance/index.html`, `quality/suspicious.html` ;
- `onclick` inline de `_grid.html`, `movie_detail.html`, `series_detail.html`, `quality/_suspicious_list.html` ;
- copie `.part` + `os.replace` pour la migration NAS ;
- pré-vérification des conflits dans `series_renamer` ;
- `asyncio.Lock` sur `ShareService`, timeout sur `conflict_event.wait()`.

Le contrôle `PRAGMA foreign_key_check` annoncé comme préalable n'est pas tracé (je l'ai fait : 0 violation). Les commits ne listent pas ce qui reste.

### I2 — Format : 6 fichiers rendus non conformes · Info
`ruff format --check` : 29 fichiers à reformater contre 23 avant sur le même périmètre (par exemple `hardlink_service.py`, `sandbox_service.py`, `player.py`, `test_audit_lot1.py`). Aucune nouvelle erreur `ruff check`.

### I3 — Traçabilité de l'audit d'origine · Info
Le plan référence `~/.gemini/antigravity/brain/.../audit_croise_cineorg.md`, hors dépôt. Les trois commits sont monolithiques et sans identifiants de constats : aucune contre-vérification constat par constat n'est possible. Le protocole croisé recommande un commit par constat, `fix(<zone>): <ID> …`.

### I4 — Recalcul de complétude muet dans `validate batch` · Info
`validate_commands.py:204-205` : `except Exception: pass`. Un échec TVDB laisse la complétude obsolète sans aucun message. Recommandation : au minimum un `logger.warning`.

## 5. Conformité à la spécification

| Exigence (source) | Statut | Commentaire |
|---|---|---|
| Plan L1 « Éliminer tout risque de perte de fichiers vidéo » | Partiel | Sandbox, hardlinks et transferer OK ; **C1 ajoute un nouveau risque**. |
| Plan L2 « `--dry-run` ne touche ni `PendingValidation` existants ni Movie/Series/Episode » | Non conforme | M3. |
| Plan L2 « FK ON après `foreign_key_check` » | Partiel | Aucune violation existante, mais les chemins de suppression n'ont pas été adaptés (M2). |
| Plan L3 « normalisation accents/casse dans `get_priority_genre()` » | Conforme à la lettre, divergent dans l'effet | M1 : 249 films reclassés. |
| Plan L1 « `shlex.quote` dans `_launch_ssh` » | Régression | M4. |
| CLAUDE.md « mettre à jour le README après un changement de comportement visible » | Non fait | Le reclassement, le WAL/sauvegardes et la détection des films à plat ne sont pas documentés. |
| CLAUDE.md / mémoire « bumper via `cz bump` » | Conforme | `2.27.0 → 2.27.1` (étiqueté `fix`, alors que le changement de comportement relèverait plutôt d'un `feat`/minor). |

## 6. Plan de remédiation priorisé

1. **C1** — `existing_dir` au niveau fichier pour les films à plat, plus un garde-fou « un seul fichier vidéo » dans `_sandbox_existing` — effort S. **Bloquant avant tout redémarrage du service.**
2. **M3** — dry-run sans persistance, ou nettoyage par ids réellement insérés — effort M.
3. **M2** — rattachement exhaustif des épisodes absorbés, suppression des enfants avant les parents (`duplicates.py`, `maintenance.py`), opérations disque après commit — effort M.
4. **M4** — découper la commande avec `shlex.split` puis citer chaque argument — effort S.
5. **M1** — décision métier sur la hiérarchie des genres (à trancher par l'utilisateur), puis tests figés — effort S à M.
6. **m3** — procédure de sauvegarde compatible WAL, plus README — effort S.
7. **m1**, **m2** — effort S chacun.
8. **I1 à I4** — finir les points du plan et passer `ruff format` sur les fichiers touchés.

## 7. Droit de réponse de l'auteur (à remplir par l'IA A)

| ID | Réponse (ACCEPTÉ / CONTESTÉ / PRÉCISÉ) | Argument ou preuve | Commit du correctif |
|---|---|---|---|
| C1 | ACCEPTÉ | Régression critique avérée. Pour un film à plat, `DuplicateDetector` renvoie désormais `existing_dir = entry` (le fichier/symlink lui-même) et `_sandbox_existing()` traite directement le cas fichier/symlink (déplace la seule cible résolue, supprime le seul symlink) avec garde-fou refusant tout dossier contenant > 1 vidéo lorsque `episode_key` est absent. Preuve `test_n6_keep_new_sandboxes_whole_subdivision.py` + `TestC1FlatMovieSandbox` passent. | `3462378` |
| M1 | ACCEPTÉ | Reclassement involontaire de 249 films confirmé via `n5_genre_folder_shift.py`. Correspondance exacte restaurée dans `get_priority_genre()` (242 reclassements éliminés). L'entrée `"familial": "Films pour enfants"` dans `GENRE_FOLDER_MAPPING` est conservée après vérification sur `cineorg.db` : elle ne touche que 7 films, dont 5 résident déjà physiquement dans `/media/NAS64/Films/Films pour enfants/`. Test `TestM1GenreHierarchyStability` ajouté. | `ce2b4bd` |
| M2 | ACCEPTÉ | Régression FK confirmée. Dans `SeriesMergeService`, `_detect_conflicts` n'exclut plus les doublons absorbés d'un même épisode, `merge()` filtre l'étape 3 par `conflict_absorbed_ids` (ids exacts), déduplique les `session.delete(loser)` et flushe la suppression d'`absorbed` **avant** toute mutation de symlink sur disque. Suppression des enfants + `flush()` ajoutés avant parent dans `duplicates.py` (`MoviePartModel` + `PendingValidationModel`), `maintenance.py` (`PendingValidationModel`) et `delete.py`. Preuve `test_n3_merge_duplicate_episode.py` + `TestM2ForeignKeysOnDeletes` passent. | `9cf928c` |
| M3 | ACCEPTÉ | Régression confirmée. `WorkflowState` suit désormais `created_pending_ids` et `matching_step.py` n'ajoute à `created_video_file_ids` que les `VideoFile` réellement insérés. `_cleanup_dry_run()` supprime par ids créés (ou uniquement la `PendingValidation` la plus récente en fallback) et ne supprime un `VideoFile` que s'il n'est plus référencé par aucune `PendingValidation`. Preuve `test_n4_dryrun_touches_web_queue.py` + `TestM3DryRunProtectsWebQueue` passent. | `70558cc` |
| M4 | ACCEPTÉ | Régression confirmée sur `env DISPLAY=:0 mpv`. `_launch_ssh()` découpe désormais `cmd` via `shlex.split(cmd)` puis cite chaque argument individuellement avant `--` et `shlex.quote(mapped)`. Preuve `test_n2_ssh_command_quote.py` + `TestM4SshCommandQuoting` (incluant `$(id)` dans le nom de fichier) passent. | `cdce948` |
| m1 | ACCEPTÉ | Double comptage cross-seed confirmé. `_purge_with_client()` maintient un ensemble `purged_ids` partagé entre torrents afin de ne supprimer/compter chaque `HardlinkModel` qu'une seule fois tout en retirant bien tous les torrents concernés. Preuve `test_n1_crossseed_purge.py` + `TestM1MinorCrossSeedPurge` passent. | `4edb262` |
| m2 | ACCEPTÉ | Faux négatif confirmé. `_extract_movie_part()` ne recherche le marqueur de partie qu'**après** `(Année)`, et `_find_replacement()` tente aussi le préfixe complet avant `(Année)` lorsque `guessit` tronque un sous-titre (`Hunger Games - La Révolte, partie 2`, `Harry Potter… Part 2`). Test `TestM2MinorSandboxTitleWithPart` passe (tout en gardant `Nymphomaniac (2013) Partie 2` bloqué si seule Partie 1 existe). | `53be847` |
| m3 | ACCEPTÉ | Procédure de sauvegarde cohérente à chaud en mode WAL (`sqlite3 cineorg.db ".backup …"` et `VACUUM INTO`) documentée dans `README.md` (section Dépannage), en avertissant contre `cp cineorg.db` seul. | `5ba8c68` |
| I1 | PRÉCISÉ | Complété : échappement DOM/JS sur `transfer/_progress.html`, `maintenance/index.html`, `quality/suspicious.html`, migration `onclick` → `data-*` sur `_grid.html`, `movie_detail.html`, `series_detail.html`, `quality/_suspicious_list.html`, verrou `_SHARE_LOCK = asyncio.Lock()` sur `ShareService`, et timeout 30 min (fallback `skip`) sur `conflict_event.wait()` dans `transfer.py`. Précision : `src/services/migration/` est ignoré par `.gitignore` (le correctif `compute_full_file_hash` y est appliqué en local mais non suivi par git) ; le contrôle préalable `PRAGMA foreign_key_check` avait bien été exécuté en lecture seule (0 violation) avant l'activation des FK. | `dbe6f6c` |
| I2 | ACCEPTÉ | `ruff format` appliqué sur tous les fichiers modifiés ayant régressé depuis `1a5214d` (`sandbox_service.py`, `series_renamer.py`, `test_audit_lot1.py`, ainsi que chaque fichier touché en round 2). Zéro régression `ruff format --check` restante hors scripts de preuve. | `a0ef42b` |
| I3 | ACCEPTÉ | Rapport d'audit initial copié et commité dans `docs/audits/2026-12-04-audit-initial-gemini.md`, et protocole round 2 appliqué strictement à raison d'un commit `fix(<zone>): <ID> …` par constat. | `ae48040` |
| I4 | ACCEPTÉ | Remplacé `except Exception: pass` dans `validate_commands.py` par `logger.warning("Recalcul complétude post-transfert échoué : {}", exc)`. | `35abd4e` |

## 8. Contre-vérification (à remplir par l'auditeur, round 2)

| ID | Verdict (CLOS / ROUVERT / MAINTENU) | Vérification effectuée |
|---|---|---|

## Annexes

### A. Fichiers lus
Diff intégral `1a5214d..7f41fb7` (`git diff --stat` : 78 fichiers). Contexte lu pour juger les changements :
- `sandbox_service.py`, `sandbox_audit.py` (identification et remplaçants), `web/routes/maintenance.py:80-115, 1240-1262` ;
- `hardlink_service.py` (entier), `tests/unit/test_hardlink_service_deluge.py` (fixtures) ;
- `transferer.py:215-290, 387-412`, `web/routes/transfer.py:150-365, 720-830` ;
- `series_renamer.py:60-330`, `series_merge.py:160-385`, `tests/unit/test_series_merge.py` ;
- `player.py`, `player_profiles.py`, `player_profiles.json` (hôtes masqués), `web/routes/config.py:160-380` ;
- `models.py` (FK), `database.py`, les dépôts `video_file`, `pending_validation`, `episode`, `movie`, `series` ;
- `web/routes/library/delete.py`, `trash.py`, `duplicates.py:235-270` ;
- `workflow_service.py`, `matching_step.py`, `transfer_step.py`, `validate_commands.py`, `auto_validator.py`, `validation.py` ;
- `batch_builder.py:495-520, 700-910, 1085-1150`, `organizer.py:95-185`, `constants.py:55-75, 155-185`, `cleanup/analyzers.py:195-250` ;
- `duplicate_detector.py:250-425`, `migration/transfer_executor.py:100-260`, `media_info.py` (`Resolution.label`) ;
- `movies_enricher.py`, `series_enricher.py` (sémantique de `preserve_overrides`), `file_system.py:115-175`, `scanner.py:270-320`.

### B. Scripts de preuve et sorties
Dans `docs/audits/2026-12-04-preuves/`, à lancer depuis la racine du dépôt (`uv run --extra dev pytest -q -s <script>`). Un échec = constat reproduit :
- `test_n6_keep_new_sandboxes_whole_subdivision.py` → C1
- `n5_genre_folder_shift.py <db> <sortie.json>` (à lancer avec le code de base puis HEAD via `PYTHONPATH`) → M1
- `test_n3_merge_duplicate_episode.py`, `n2b_uow_fk_probe.py` → M2
- `test_n4_dryrun_touches_web_queue.py` → M3
- `test_n2_ssh_command_quote.py` → M4
- `test_n1_crossseed_purge.py` → m1
- `sorties.txt` : sorties brutes sur `7f41fb7`.

### C. Pistes écartées
- **Masquage des secrets → écrasement des clés au save** : écarté. Seuls `tmdb_api_key`/`tvdb_api_key` sont des champs secrets, et le POST ignore les valeurs qui commencent par `••••` ou sont vides.
- **Purge cross-seed → `session.delete` sur une ligne déjà supprimée = crash** : écarté. Aucune exception, seulement le double comptage m1.
- **`foreign_keys=ON` → erreurs sur des orphelins historiques** : écarté. `foreign_key_check` = 0 sur la base de prod.
- **Lignes `pending_validations` qui bloqueraient la suppression de films ou d'épisodes de la bibliothèque** : écarté aujourd'hui (0 ligne en prod). Le risque reste transitoire, voir M2 (`maintenance.py`).
- **Hash intégral de la migration NAS incompatible avec les hash échantillonnés en base** : écarté. La source et la destination sont hachées avec la même fonction, et aucune comparaison n'est faite avec `file_hash`.
- **`quality_scorer` via `Resolution.label`** : écarté. Les libellés `4K/1080p/720p/SD` correspondent à la table.
- **`delete.py` (film + parties, série + épisodes)** : écarté. Gemini a ajouté des `flush()` intermédiaires qui ordonnent correctement les suppressions.
- **`series_renamer` : le filtre des noms structurels écarterait des séries courtes (« 24 », « V »)** : écarté. Les dossiers canoniques portent l'année (« 24 (2001) »).
- **`atomic_move` qui lèverait au lieu de renvoyer `False`** : écarté. Le `try/except` externe renvoie toujours `False`.
