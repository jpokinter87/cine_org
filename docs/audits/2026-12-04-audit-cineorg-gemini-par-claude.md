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
| I1 | PRÉCISÉ | Complété : échappement DOM/JS sur `transfer/_progress.html`, `maintenance/index.html`, `quality/suspicious.html`, migration `onclick` → `data-*` sur `_grid.html`, `movie_detail.html`, `series_detail.html`, `quality/_suspicious_list.html`, verrou `_SHARE_LOCK = asyncio.Lock()` sur `ShareService`, et timeout 30 min (fallback `skip`) sur `conflict_event.wait()` dans `transfer.py`. *(Erratum round 3 : contrairement à ce que j'avais écrit à tort en round 2, `src/services/migration/` est bien suivi par git et le correctif `compute_full_file_hash` figurait déjà dans `db77d3d`.)* Le contrôle préalable `PRAGMA foreign_key_check` avait bien été exécuté en lecture seule (0 violation) avant l'activation des FK. | `dbe6f6c` |
| I2 | ACCEPTÉ | `ruff format` appliqué sur tous les fichiers modifiés ayant régressé depuis `1a5214d` (`sandbox_service.py`, `series_renamer.py`, `test_audit_lot1.py`, ainsi que chaque fichier touché en round 2). Zéro régression `ruff format --check` restante hors scripts de preuve. | `a0ef42b` |
| I3 | ACCEPTÉ | Rapport d'audit initial copié et commité dans `docs/audits/2026-12-04-audit-initial-gemini.md`, et protocole round 2 appliqué strictement à raison d'un commit `fix(<zone>): <ID> …` par constat. | `ae48040` |
| I4 | ACCEPTÉ | Remplacé `except Exception: pass` dans `validate_commands.py` par `logger.warning("Recalcul complétude post-transfert échoué : {}", exc)`. | `35abd4e` |
| M5 | ACCEPTÉ | Régression confirmée par `test_n8_sandbox_part_noncanonical.py`. Dans `_extract_movie_part()` (`sandbox_audit.py`), la restriction « après `(Année)` » ne s'applique désormais qu'aux noms canoniques contenant `(YYYY)` ; pour les noms non canoniques sans parenthèses (ex. `Kill.Bill.2003.CD2.avi`, `Kill.Bill.2003.Part.2.1080p.mkv`), la recherche sur tout le nom (séparateurs `[\s._-]*`) et le repli guessit `part`/`cd` sont restaurés. Preuve `test_n8` (2/2) + `TestM5SandboxNonCanonicalPart` + `TestM2MinorSandboxTitleWithPart` passent. | `a6ceb96` |
| m4 | ACCEPTÉ | Comportement silencieux corrigé dans `transfer.py` : `_sandbox_existing()` retourne désormais `bool` (`False` si bloqué par garde-fou anti-subdivision / dossier multi-vidéos ou chemin storage introuvable) et les 4 appelants (`keep_new` / `keep_both`, pré-résolu et interactif) annulent le transfert en journalisant et en ajoutant une erreur explicite (`remplacement non effectué : ancien conservé, sandbox bloqué`) sans créer de doublon. Test `TestM4MinorSandboxBlockedFeedback` + `test_n6` passent. | `8f4f468` |
| m5 | ACCEPTÉ | Doublon préexistant confirmé par `test_n7_merge_two_better_absorbed.py`. Dans `SeriesMergeService._detect_conflicts()`, les conflits sont regroupés par épisode récipiendaire et seule la meilleure copie unique entre le récipiendaire et toutes les copies absorbées est désignée gagnante (`kept="absorbed"`), les autres étant marquées perdantes (`kept="recipient"`). Preuve `test_n7` (`[(1, 1, 'a2.mkv')]`) + `test_n3` + `TestM5MinorSeriesMergeMultipleBetterAbsorbed` passent. | `8420a4d` |
| m6 | ACCEPTÉ | Effet de bord de m4 confirmé par `test_n9_sandbox_broken_existing.py`. Dans `_sandbox_existing()` (`transfer.py`), lorsque `_resolve_storage_path` renvoie `None`, on distingue désormais la présence de cibles vivantes (subdivision rejetée ou fichier hors `storage_dir` → `False`, bloqué) d'un dossier ne contenant plus que des symlinks cassés (nettoyage des symlinks cassés et des sous-dossiers vides → `True`, remplacement autorisé). Preuve `test_n9` + `TestM6MinorSandboxBrokenExisting` (films cassés, série cassée par épisode, subdivision vivante et cible hors `storage_dir` toujours bloquées) passent. | `ac3f1d9` |

## 8. Contre-vérification (à remplir par l'auditeur, round 2)

Contre-vérification faite par Claude (IA B) le 2026-12-04, sur le SHA `5b27372`. Elle couvre les commits `3462378..5b27372`, soit 12 commits de correctifs plus la section 7.

**Contrôles relancés**
- `uv run --extra dev pytest -q` : **1826 passed**. Il y en avait 1818 sur `7f41fb7`.
- `ruff check` sur les 20 fichiers Python du round 2 : 2 erreurs, F401 et F811 sur `Confirm` dans `validate_commands.py`. Les deux existaient déjà sur `267fe1c`.
- `ruff format --check` sur ces 20 fichiers : tous conformes.
- Sur l'ensemble du diff depuis `1a5214d` (71 fichiers) : 17 erreurs `ruff check` et 18 fichiers à reformater. La base en comptait 23 et 23.
- Les scripts de preuve `test_n1`, `n2`, `n3`, `n4` et `n6` **passent** tous les cinq. Les sorties sont dans `sorties.txt`, section « Round 3 ».

| ID | Verdict (CLOS / ROUVERT / MAINTENU) | Vérification effectuée |
|---|---|---|
| C1 | **CLOS** | `test_n6` passe : seul `Dikkenek` part au sandbox et les deux symlinks voisins restent en place. Le seul autre consommateur de `existing_dir`, `_sandbox_existing`, est adapté (cas 0, fichier ou symlink). Les clés `_moved_to_sandbox` et l'affichage (`existing_path`) restent cohérents. Le garde-fou ajouté a un effet de bord : voir **m4**. |
| M1 | **CLOS** (précisé) | `n5` a été rejoué sur la base de prod, ouverte en lecture seule, avec le code de `1a5214d` puis celui de HEAD : **7 écarts au lieu de 249**, tous du type `Drame → Films pour enfants` (genre `Familial`). 5 des 7 fichiers sont déjà physiquement sous `Films/Films pour enfants/` (ids 3972, 3979, 3996, 4006, 4073) : le nouveau classement corrige donc la base au lieu de la dégrader. Les 2 autres (`Les Vacances de Mr. Bean` sous `Comédie/`, `Back Stage` sous `Films muets ou anciens/`) ne correspondaient pas non plus à l'ancien calcul (`Drame`). L'argument de Gemini est vérifié. La hiérarchie restaurée est celle d'avant le lot 3, c'est-à-dire l'option (a) recommandée à l'utilisateur. |
| M2 | **CLOS** | `test_n3` passe : il ne reste plus d'épisode orphelin et plus aucune `IntegrityError`. Dans `merge()`, la fiche absorbée est désormais supprimée et flushée avant toute mutation de symlink. `duplicates.py`, `delete.py` et `maintenance.py` suppriment maintenant les `PendingValidation` et les `MoviePart` avant leur parent. La nouvelle preuve `test_n7` révèle un doublon d'épisode **qui existait déjà avant**, voir **m5**. |
| M3 | **CLOS** | `test_n4` passe : la validation web est conservée et il n'y a plus d'exception. `matching_step` ne compte plus un `VideoFile` réutilisé, et `PendingValidationRepository.save()` insère toujours une nouvelle ligne (pas d'upsert par `video_file_id`), donc `created_pending_ids` ne désigne que des lignes du dry-run. Un `VideoFile` encore référencé n'est plus supprimé. |
| M4 | **CLOS** | `test_n2` passe : la commande devient `env DISPLAY=:0 echo -- '…'` avec rc = 0. Chaque argument est cité séparément et `$(id)` reste inerte. |
| m1 | **CLOS** | `test_n1` passe. Le dédoublonnage par `purged_ids` est appliqué au comptage, à la suppression en base et à `freed_paths`. |
| m2 | **CLOS** pour le cas signalé | Les cas `Hunger Games… partie 2 (2015)` et `… Part 2 (2011)` sont désormais `REPLACED`. En revanche, le correctif crée une régression dangereuse sur les noms non canoniques : voir **M5**. |
| m3 | **CLOS** | La procédure `.backup` / `VACUUM INTO` est documentée dans le README, section Dépannage. |
| I1 | **CLOS** (avec réserve sur le constat écrit) | J'ai relu l'échappement (`esc()` et `replaceChildren` sur `_progress.html`, `maintenance/index.html` et `suspicious.html`), la migration `onclick` → `data-*`, le verrou `_SHARE_LOCK` (un seul worker) et le timeout de 30 min qui se replie sur `skip` (branche `else` → « Doublon ignoré »). Tout est correct. **Inexact dans la réponse** : `src/services/migration/` n'est **pas** ignoré par git. `git check-ignore` ne renvoie rien, le package est suivi, et le correctif `compute_full_file_hash` est bien commité (`db77d3d`, lot 2). |
| I2 | **CLOS** | Les 20 fichiers du round 2 sont conformes. Le solde global est meilleur que sur la base (18 contre 23). |
| I3 | **CLOS** | Le rapport d'origine est archivé (`docs/audits/2026-12-04-audit-initial-gemini.md`) et chaque constat a son commit. Deux écarts de procédure, sans effet sur le code : `audit-state.json` n'a pas été mis à jour, et les commits ont été faits et poussés directement sur `master`, sans branche, PR ni bump de version. |
| I4 | **CLOS** | `logger.warning(...)` à la place du `pass`. |

### 8.1 Nouveaux constats (round 3)

#### M5 — Audit sandbox : la partie 2 d'un film au nom non canonique est déclarée « Remplacée » par la partie 1 · Majeur · CONFIRMÉ
- **Localisation** : `src/services/sandbox_audit.py:202-219` (`_extract_movie_part`), introduit par `53be847` (correctif de m2).
- **Constat** : le marqueur de partie n'est plus cherché qu'après `(Année)`, et le repli guessit `part`/`cd` a été retiré. Un nom de release comme `Kill.Bill.2003.CD2.avi` (année sans parenthèses) est pourtant accepté par `_identify` (guessit y trouve `year=2003`), mais `_extract_movie_part` renvoie `None`. On a alors `expected_part = 1`, et le fichier vivant de la partie 1 est pris pour son remplaçant.
- **Preuve** : `test_n8_sandbox_part_noncanonical.py`. Sur `5b27372` : `Kill.Bill.2003.CD2.avi → replaced …/Kill Bill (2003) FR 1080p.mkv` et `Kill.Bill.2003.Part.2.1080p.mkv → replaced`, donc 2 échecs. Sur `7f41fb7` : `missing None` dans les deux cas, donc 2 réussites.
- **Impact** : le statut `replaced` rend le fichier **purgeable** (`maintenance.py:150`, badge « Une version vit dans la vidéothèque »). La seule copie de la partie 2 peut donc être supprimée définitivement par une purge du sandbox. Ce cas n'est pas théorique : le storage de prod contient des noms non canoniques (par exemple `Playing.with.Fire.2019.MULTi…mkv`).
- **Correctif recommandé** : si le nom contient `(Année)`, chercher le marqueur après l'année. Sinon, garder l'ancienne recherche sur tout le nom **et** le repli guessit `part`/`cd`. Dans le doute (marqueur ambigu), conserver le statut le plus prudent (`MISSING`).
- **Test de non-régression** : `test_n8` (les 2 cas paramétrés doivent passer), plus les cas de `TestM2MinorSandboxTitleWithPart`.

#### m4 — Garde-fou C1 : le blocage du sandbox est silencieux et le transfert « Remplacement » continue · Mineur · PROBABLE
- **Localisation** : `src/web/routes/transfer.py:371-386` (garde-fou de `_sandbox_existing`) et ses 4 appelants (`:804`, `:861`, `:1014`, `:1058`).
- **Constat** : quand le dossier du film existant contient plus d'une vidéo (film en plusieurs parties dans son dossier, bonus vidéo), `_sandbox_existing` journalise `BLOQUÉ` puis fait un `return` sans erreur. L'appelant transfère quand même le nouveau fichier et affiche un remplacement réussi.
- **Impact** : l'ancienne et la nouvelle version coexistent, et l'utilisateur croit avoir remplacé l'ancienne. Aucune perte de données, mais un doublon silencieux.
- **Correctif recommandé** : lever une exception, ou renvoyer un booléen, pour que l'appelant affiche « remplacement non effectué, ancien conservé ». Le plus prudent est de ne pas transférer, ou de transférer en signalant clairement le doublon.

#### m5 — Fusion de séries : deux copies absorbées d'un même épisode, toutes deux meilleures, sont rattachées toutes les deux · Mineur · CONFIRMÉ · préexistant
- **Localisation** : `src/services/series_merge.py:182-212` (`_detect_conflicts`) et `:321-347` (`_resolve_conflicts`).
- **Constat** : chaque copie absorbée est comparée **séparément** à l'épisode du récipiendaire. Si les deux le battent, les deux sont jugées `absorbed` et rattachées à R.
- **Preuve** : `test_n7_merge_two_better_absorbed.py` donne `épisodes sous R : [(1, 1, 'a1.mkv'), (1, 1, 'a2.mkv')]`. Le résultat est **identique sur `1a5214d`** : ce n'est pas une régression du round 2.
- **Impact** : un doublon d'épisode reste en base après la fusion, avec une possible collision de symlink canonique. Le cas est rare, car il faut une fiche absorbée qui contient déjà un doublon.
- **Correctif recommandé** : regrouper les conflits par épisode du récipiendaire, garder la meilleure de toutes les copies, et traiter les autres comme perdantes (ou les signaler).

### 8.2 Bilan du round 3
- **Clos** : C1, M1, M2, M3, M4, m1, m2, m3, I1, I2, I3, I4.
- **Ouverts (nouveaux)** : **M5** (majeur, régression introduite par le correctif m2, à corriger avant toute purge du sandbox), m4 et m5.
- **Redémarrage du service** : les constats qui le bloquaient (C1, M2, M3) sont clos. M5 ne touche que l'audit et la purge du sandbox, qui sont déclenchés à la main : on peut redémarrer à condition de **ne lancer aucune purge du sandbox** avant la correction de M5.

### 8.3 Contre-vérification des réponses du round 3 (round 4)

Contre-vérification faite par Claude le 2026-12-04, sur le SHA `ac46a3a`. Elle porte sur les commits `a6ceb96`, `8f4f468` et `8420a4d`, ainsi que sur les réponses de Gemini en section 7. J'ai vérifié que le commit `8119598` reprend tel quel le round 3 que j'avais rédigé : aucune modification.

**Contrôles relancés**
- `uv run --extra dev pytest -q` : **1833 passed**, contre 1826 au round 3.
- `ruff check` et `ruff format --check` sur les 4 fichiers modifiés (`sandbox_audit.py`, `series_merge.py`, `web/routes/transfer.py` et `tests/unit/test_audit_round3.py`) : aucune erreur, tous conformes.
- Scripts de preuve `test_n1` à `test_n8` : les **8 passent**, dont `test_n7` (`[(1, 1, 'a2.mkv')]`) et `test_n8` (`missing None` dans les 2 cas).

| ID | Verdict | Vérification effectuée |
|---|---|---|
| M5 | **CLOS** | `_extract_movie_part` cherche le marqueur après `(Année)` seulement quand le nom est canonique. Sinon, il revient à la recherche sur tout le nom puis au repli guessit `part`/`cd`. `test_n8` passe : les 2 cas sortent en `missing`, la purge est donc bloquée. Les cas `Hunger Games… partie 2 (2015)` et `Harry Potter… Part 2 (2011)` de m2 restent `REPLACED`. Dans le doute, l'erreur reste du côté prudent : un nom de release contenant « Partie 2 » dans le titre donne `MISSING`, jamais `REPLACED`. |
| m4 | **CLOS** | `_sandbox_existing` renvoie maintenant un `bool`. Les 4 appelants (`keep_new` et `keep_both`, en résolution préalable comme interactive) annulent le transfert, comptent une erreur et affichent « remplacement non effectué : ancien conservé ». Il n'y a plus de doublon silencieux. Le correctif a un effet de bord, décrit en **m6**. |
| m5 | **CLOS** | Les conflits sont regroupés par épisode du récipiendaire, et une seule copie, la meilleure, gagne. `test_n7` passe : la fusion ne garde que `a2.mkv`. Les ids du récipiendaire et des absorbés appartiennent à la même table, donc `best.id == ep.id` ne peut pas créer de collision. `test_n3` passe toujours. |
| I1 | **CLOS** | L'erratum sur `src/services/migration/` est ajouté dans la section 7. |

#### m6 — « Remplacer » est refusé quand l'existant n'a plus de fichier storage · Mineur · CONFIRMÉ
- **Localisation** : `src/web/routes/transfer.py:330-334`, où `_resolve_storage_path` renvoie `None` et entraîne `return False`. Les 4 appelants annulent alors le transfert (`if not sandbox_ok: … continue`). Introduit par `8f4f468`, le correctif de m4.
- **Constat** : un dossier de film existant qui ne contient plus que des symlinks cassés, parce que le fichier storage a déjà disparu, est traité comme un « sandbox bloqué ». Le nouveau fichier n'est jamais transféré, et le message « ancien conservé » est faux : il n'y a plus d'ancien. Avant `8f4f468`, le transfert avait lieu.
- **Preuve** : `test_n9_sandbox_broken_existing.py` donne `_sandbox_existing -> False`, soit 1 échec.
- **Impact** : il est impossible de remplacer un média dont l'ancienne copie est perdue, c'est-à-dire justement le cas où le remplacement est le plus utile. Contournement : supprimer d'abord les symlinks cassés (`repair-links` ou `cleanup`). Il n'y a aucun risque de perte de données. En prod, les 5 898 films et 21 273 épisodes ont tous leur `file_path` sous `storage_dir`, donc la variante « storage hors `storage_dir` » ne se produit pas.
- **Correctif recommandé** : séparer les deux causes de `False`. Si aucun symlink de `existing_dir` ne pointe vers une cible existante, il n'y a rien à protéger : supprimer les symlinks cassés et renvoyer `True`. Garder `False` uniquement pour les blocages par garde-fou (subdivision, dossier multi-vidéos).
- **Test de non-régression** : `test_n9`.

### 8.4 Bilan du round 4
- **Clos** : l'ensemble des constats du round 1 et du round 3 (C1, M1 à M5, m1 à m5, I1 à I4).
- **Ouvert** : **m6** (mineur, effet de bord de m4).
- **Prod** : la réserve sur la purge du sandbox est levée, puisque M5 est clos. Le redémarrage de `cineorg.service` n'est bloqué par aucun constat. m6 ne gêne que le remplacement d'un existant déjà disparu.

### 8.5 Contre-vérification de m6 (round 5)

Contre-vérification faite par Claude le 2026-12-04, sur le SHA `72cf74d` (correctif `ac3f1d9`).

**Contrôles relancés**
- `uv run --extra dev pytest -q` : **1837 passed**, contre 1833 au round 4.
- `ruff check` et `ruff format --check` sur `web/routes/transfer.py` et `tests/unit/test_audit_round3.py` : aucune erreur, tous deux conformes.
- Scripts de preuve `test_n1` à `test_n9` : les **9 passent**. `test_n9` donne `_sandbox_existing -> True`.

| ID | Verdict | Vérification effectuée |
|---|---|---|
| m6 | **CLOS** | Quand `_resolve_storage_path` ne trouve rien, `_sandbox_existing` distingue désormais deux cas. S'il reste une cible vivante (symlink résolu, ou fichier ordinaire), il renvoie `False` et le blocage est maintenu. Sinon, il supprime les symlinks cassés (seulement ceux de l'épisode visé pour une série) et les dossiers devenus vides, puis renvoie `True`. Ce nettoyage ne peut supprimer que des symlinks et des dossiers vides : un fichier ordinaire fait passer `has_live` à vrai et bloque l'opération. Les blocages des correctifs C1 et m4 restent intacts : ils sont couverts par `TestM6MinorSandboxBrokenExisting`, qui teste une subdivision vivante et une cible hors `storage_dir`. |

**Remarques sans constat**
- Un fichier ordinaire non vidéo présent dans le dossier `video/`, par exemple un `.nfo` écrit par un media center, suffit à maintenir le blocage. Le comportement reste donc prudent, identique à celui d'avant m6.
- Une boucle de symlinks fait lever une exception à `resolve()`. Elle est rattrapée par le `except Exception` des appelants et devient `sandbox_ok = False` : le remplacement est bloqué, sans plantage.

### 8.6 Bilan final
- **Tous les constats sont clos** : C1, M1 à M5, m1 à m6, I1 à I4. Aucun n'est contesté ni en arbitrage.
- **Prod** : aucune réserve. Le redémarrage de `cineorg.service` et la purge du sandbox sont possibles.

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
- `test_n7_merge_two_better_absorbed.py` → m5 (round 3)
- `test_n8_sandbox_part_noncanonical.py` → M5 (round 3)
- `test_n9_sandbox_broken_existing.py` → m6 (round 4)
- `sorties.txt` : sorties brutes sur `7f41fb7`, puis section « Round 3 » sur `5b27372`.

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
