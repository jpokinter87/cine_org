# Audit de code — CineOrg (évolutions `v2.27.1 → v2.40.0`)

| Champ | Valeur |
|---|---|
| Auteur du code | Claude (IA A) — PRs #40 à #61 (`84243ac..021f876`) |
| Auditeur | Gemini (IA B) |
| Date | 2026-12-26 |
| Dépôt / SHA audité | `/home/jp/PythonProject/cine_org` @ `021f876` (base de comparaison : `84243ac`, clôture audit du 04/12/2026) |
| État structuré | `docs/audits/audit-state-2026-12-26.json` |
| Périmètre | Diff `84243ac..021f876` : 153 fichiers, +16 914/−10 342 — quatre piliers fonctionnels : (1) écran Import unique, transfert différé, scan incrémental et garde téléchargements ; (2) détecteur/fusionneur de découpage de saison, `episode_remap`, regroupement dossiers séries sans année et `SeriesRenamer` ; (3) vérification par le générique (OCR, copyright, casting, ouverture séries), recherche par ID externe et clients TMDB/TVDB/matcher ; (4) films multi-versions, recherche AKAs IMDb, corbeille/maintenance, doublons homonymes et `is_master_request`. |
| Contexte réseau | Réseau local de confiance (durcissement auth/CSRF différé aux futurs développements Tailscale), avec contrôle d'accès machine maître (`is_master_request`) sur les opérations destructrices. |
| Round | 1 (audit initial) |

---

## 1. Synthèse exécutive

Les évolutions `v2.27.1 → v2.40.0` apportent des avancées majeures : écran Import unifié, création des fiches différée après déplacement réel, garde téléchargements inachevés, fusion sans réencodage des épisodes livrés en plusieurs parties (avec préservation des hardlinks Deluge), films multi-versions, recherche par titres alternatifs IMDb, et vérification des candidats par lecture OCR du générique. La suite de tests atteint désormais **2 155 tests** (+318 depuis le 4 décembre) et la base de production présente **0 violation FK**.

**Cependant, 5 constats critiques confirmés (dont 4 reproduits par scripts dédiés) et 14 constats majeurs méritent correction :**

1. **C1** *(régression `6c91825`)* — En fin de transfert web (`_run_web_transfer`), `persist_transfers()` est déclenché pour tout élément dont le chemin `destination` existe sur disque, **y compris si le transfert a été refusé ou ignoré** (`keep_old`, `keep_old_trash`, `skip`, `DUPLICATE`, sandbox bloqué). Choisir « Garder l'ancien » sur un doublon écrase donc la fiche DB existante avec les métadonnées techniques du fichier rejeté.
2. **C2** *(nouveau `365e654`)* — `solve_split()` explore en backtracking $O(3^N)$ sans mémoïsation : sur une saison longue d'épisodes courts sans solution valide en fin de saison, le scan gèle le CPU pendant des minutes voire des heures.
3. **C3** *(nouveau `365e654`/`2ab25d4`)* — `run_split()` retire le groupe d'`anomaly_groups` **avant** d'appeler `validate_season()` (qui utilise 3 sessions non atomiques). Si `validate_season()` échoue à mi-parcours, le garde-fou anti-rangement est levé alors que la saison est dans un état incohérent.
4. **C4** *(préexistant aggravé par `dc167bc`)* — Les routes corbeille dupliquées de `/maintenance` n'ont pas suivi les évolutions de `library/trash.py` : `maintenance_empty_trash` supprime physiquement un fichier sans vérifier `active_paths` (risque de perte d'un média vivant), et `maintenance_restore_trash` perd définitivement `_movie_versions` et `_movie_parts`.
5. **C5** *(préexistant sur les routes touchées par `32f654b`/`13428b1`)* — XSS réfléchi (HTML non échappé) sur les 3 endpoints `search-id`, `play-status` et `anomalies_*`, permettant de contourner `is_master_request` si ouvert depuis la machine maître (et bloquant pour un futur partage Tailscale).

> **Note d'exploitation** : **C1** et **C4** peuvent altérer ou détruire des données en usage courant (doublon tranché par « Garder l'ancien », ou restauration/vidage de corbeille via `/maintenance`). Ils constituent la priorité n° 1 avant toute opération sur doublons ou corbeille.

| Gravité | Nombre | Dont CONFIRMÉ | Reproduits par script (`2026-12-26-preuves/`) |
|---|---|---|---|
| **Critique** | **5** | 5 | 5 (`P1` à `P5`) |
| **Majeur** | **14** | 14 | 4 (`P6` à `P8` : `M2`, `M7`, `M8`, `M11`) |
| **Mineur** | **10** | 10 | — |
| **Info** | **4** | — | — |

---

## 2. Méthode et contrôles automatiques

- **Tests** : `uv run --extra dev pytest -q --tb=short` → **2 155 passed, 3 warnings** sur `021f876` (2 154 sur `b065392`).
- **Lint** (limité aux 56 fichiers `src/*.py` du diff) : `ruff check` → **10 erreurs** (imports/variables inutilisés et 1 f-string sans placeholder, préexistants dans `batch_builder.py`, `validate_commands.py`, `candidate_display.py`, `scan_step.py`, `browse.py`).
- **Format** (56 fichiers `src/*.py` du diff) : `ruff format --check` → **10 fichiers à reformater**, 46 conformes (cf. `I1`).
- **Base de prod**, ouverte strictement en lecture seule (`file:cineorg.db?mode=ro`) :
  - `PRAGMA journal_mode` = `wal`
  - `PRAGMA foreign_key_check` = **0 violation**
  - Volumétrie : 5 908 `movies`, 9 `movie_versions`, 1 046 `series`, 21 354 `episodes`, 0 `pending_validations`, 0 `video_files`, 43 830 592 `imdb_akas`.
  - Benchmark recherche AKAs (`EXPLAIN QUERY PLAN`) : utilise bien `ix_imdb_akas_tconst`, 65–184 ms à chaud (~704 ms à froid sur les films seuls).
- **Preuves reproductibles** : 8 scripts pytest (`15` cas d'échec) dans `docs/audits/2026-12-26-preuves/`, tous exécutés sur `tmp_path` et SQLite `:memory:` sans jamais toucher au disque de prod, à la base ni à Deluge. Sorties brutes dans `docs/audits/2026-12-26-preuves/sorties.txt`.
- **Limites** : pas de test dans un navigateur réel (HTMX/SSE/JS), ni contre un vrai daemon Deluge ou un montage NAS dégradé.

---

## 3. Points forts

- **Hardlinks Deluge préservés lors de la fusion de saison** : `split_merger.merge_parts` lit les parties en lecture seule, écrit dans un `.fusion.part` nettoyé en `finally`, encadre `ffprobe`/`ffmpeg` par timeouts (`PROBE_TIMEOUT = 120s`, `MERGE_TIMEOUT = 7200s`), et `settle_merged_file` transfère la rétention `HardlinkModel` vers les parties en vérifiant `os.path.samefile`.
- **Migration de schéma & FK multi-versions** : `init_db()` crée proprement `movie_versions` et ses 3 index ; `library/delete.py` et `duplicates.py` suppriment bien les `MovieVersionModel` + `flush()` avant `session.delete(movie)` (zéro crash FK).
- **Refonte écran Import propre sur le routage** : redirections `303` en place pour `/workflow/`, `/validation/`, `/transfer/`, aucune référence morte vers les anciens templates/scripts supprimés (`phantom_delete.js`, etc.).
- **Templates récents auto-échappés** : `import/_credits.html`, `import/_item.html`, `library/movie_detail.html`, `_grid.html` et `_reassociate_results.html` n'utilisent aucun `|safe` et échappent proprement les données dynamiques.
- **`_strip_year_suffix` (`tvdb_client.py:613-630`)** : sûr sur les titres contenant légitimement une année (`2001`, `1984`, `1917`, `1923`, `Blade Runner 2049`).
- **Base de test isolée (PR #61)** : `tests/conftest.py` isole désormais la base par défaut de celle de l'utilisateur.

---

## 4. Constats

### Constats Critiques

#### C1 — Persistance DB déclenchée sur des transferts NON effectués (écrasement des fiches existantes) · Critique · CONFIRMÉ
- **Origine** : Régression introduite par `6c91825` (`refactor(transfer): créer les fiches après le déplacement`).
- **Localisation** : `src/web/routes/transfer.py:1219-1231`, `src/services/transfer_persistence.py:115-167`.
- **Constat** : En fin de `_run_web_transfer`, la liste `done` passée à `persist_transfers()` sélectionne tout élément dont `Path(str(t["destination"])).exists()` est vrai, au lieu de suivre les transferts effectivement réussis (contrairement au chemin CLI `transfer_step.py:131-135` qui filtre sur `r.get("success")`). Quand le fichier cible existe déjà (doublon à nom canonique identique, `DUPLICATE`, `NAME_COLLISION`, `_sandbox_existing` bloqué, ou échec de `transfer_file`) et que l'utilisateur choisit `keep_old`, `keep_old_trash` ou `skip`, `destination.exists()` reste `True` à cause de l'ancien fichier : `persist_transfers()` écrase la fiche DB existante avec les métadonnées techniques (`resolution`, `codec_video`, `codec_audio`, `languages_json`, `file_size_bytes`, `symlink_path`) du fichier rejeté (et peut appeler `settle_merged_file` sur une source non transférée).
- **Preuve** : `test_p1_keep_old_overwrites_db.py`. Film existant `Dune (2021)` en `3840x2160 x265` (20 Go) face à un doublon `720p x264` (1 Mo) résolu par `keep_old`. Résultat observé : `transferred=0 | DB resolution='1280x720', codec='x264', size=1000000` (échec).
- **Impact** : Corruption silencieuse des fiches de bibliothèque (qualité, taille, codec, symlink) dès qu'un doublon est conservé (`keep_old` / `skip`) ou qu'un transfert échoue sur une destination déjà occupée.
- **Correctif recommandé** : Maintenir une liste explicite `transferred: list[dict]` alimentée uniquement dans `_record_transfer()` (lorsque `result.success` est vrai), et passer `transferred` à `persist_transfers()`.
- **Test de non-régression** : `test_p1_keep_old_overwrites_db.py`.

#### C2 — Explosion combinatoire $O(3^N)$ sans mémoïsation dans `solve_split` (gel CPU du scan) · Critique · CONFIRMÉ
- **Origine** : Nouveau code `365e654` (`feat/detecteur-decoupage`).
- **Localisation** : `src/services/season_split.py:81-116` (appelé à chaque scan par `src/services/anomaly_detector.py:314-316`).
- **Constat** : `_search(start, sizes)` explore récursivement les regroupements de taille `1..3` sans mémoriser les états `(start, len(sizes))` déjà démontrés sans solution. Sur une saison longue d'épisodes courts (~7 min, où `TOLERANCE_MIN_MINUTES = 4.0` admet `[3, 11]` min) sans solution valide en fin de saison, chaque étape branche sur `size=1` et `size=2` et la complexité explose exponentiellement.
- **Preuve** : `test_p2_solve_split_exponential.py` (`32 fichiers / 22 épisodes` sans solution : `1.184 s` sur `021f876`, quadruplant tous les 2 épisodes ajoutés — ~5 min à 44 fichiers, plusieurs heures à 50 fichiers).
- **Impact** : Gel du thread de scan à 100 % CPU pendant une durée arbitraire, bloquant durablement tous les boutons Import via `_busy_message`.
- **Correctif recommandé** : Ajouter un ensemble `dead: set[tuple[int, int]]` mémoïsant `(start, len(sizes))` lorsqu'aucune solution n'est trouvée dans le sous-arbre (complexité ramenée à $O(N^2)$), éventuellement assorti d'un plafond d'états.
- **Test de non-régression** : `test_p2_solve_split_exponential.py`.

#### C3 — Échec partiel non atomique dans `run_split` / `validate_season` + levée prématurée du garde-fou anti-rangement · Critique · CONFIRMÉ
- **Origine** : Nouveau code `365e654` / `2ab25d4` (`feat/detecteur-decoupage`, `fix/rangement-sans-scan`).
- **Localisation** : `src/web/season_split.py:42-76`, `src/services/split_apply.py:104-154`, `src/web/routes/import_.py:326-352`.
- **Constat** :
  1. `run_split()` commite `record_remaps()` (`:45-51`), puis **retire immédiatement `group` de `workflow.anomaly_groups` (`:58-61`) AVANT d'appeler `validate_season()`**.
  2. `validate_season()` utilise **3 sessions SQLAlchemy distinctes** (`pending_repo`, `validation_service`, `video_file_repo`, créées par `container.session` `Factory` et jamais fermées) avec un `commit()` par opération.
  3. En cas d'erreur à mi-parcours dans `validate_season()` (échec `media_info_extractor.extract`, erreur NAS sur `stat()`, `IntegrityError` FK), les `.FUSION.mkv` restent sur disque, les remaps sont commitées, une partie des pendings est supprimée, et `_unchecked_seasons_message()` **autorise désormais `POST /import/store`** sur la saison corrompue, contredisant le message affiché (*« Relance un scan avant de ranger cette saison »*).
- **Preuve** : `test_p3_split_removes_guard_before_validate.py`. Résultat observé : `anomaly_groups restants = 0`, `_unchecked_seasons_message = ''` alors que `progress.message` demande un rescan.
- **Impact** : Possibilité de ranger une saison partiellement fusionnée/renumérotée avec des numéros d'épisodes incohérents + fuite de 3 sessions SQLAlchemy par fusion.
- **Correctif recommandé** : Extraire `media_info` avant toute mutation DB, exécuter `record_remaps` + mutations `VideoFile`/`PendingValidation` dans une **unique session** (fermée en `finally`), et ne retirer `group` de `workflow.anomaly_groups` qu'**après** succès complet de `validate_season()` (en cas d'erreur, invalider `workflow_progress` pour imposer un rescan).
- **Test de non-régression** : `test_p3_split_removes_guard_before_validate.py`.

#### C4 — Corbeille `/maintenance` non alignée sur les multi-versions : perte physique de fichiers vivants et perte des versions à la restauration · Critique · CONFIRMÉ
- **Origine** : Préexistant aggravé par `dc167bc` (`feat/movie-versions`).
- **Localisation** : `src/web/routes/maintenance.py:994-1100` (à comparer avec `src/web/routes/library/trash.py:84-248`).
- **Constat** : Les routes corbeille dupliquées dans `/maintenance` (appelées par `templates/maintenance/index.html:141,245`) n'ont pas reçu les garde-fous de `library/trash.py` :
  1. `maintenance_empty_trash` (`:1076-1089`) supprime `Path(meta["file_path"])` **sans vérifier `active_paths`** (`MovieModel`, `MovieVersionModel`, `MoviePartModel`, `EpisodeModel`), ignore `_movie_versions` et `_movie_parts`, et supprime `TrashModel` même si `file_system.delete()` retourne `False`.
  2. `maintenance_restore_trash` (`:1023-1026`) ne recrée ni `_movie_versions` ni `_movie_parts` avant de supprimer `TrashModel` (`:1050`).
- **Preuve** : `test_p4_maintenance_trash_versions_and_active.py` (2 échecs : `versions restaurées via /maintenance : 0`, `fichier actif encore sur disque : False`).
- **Impact** : Suppression physique définitive d'un fichier média appartenant à une fiche active (doublon DB mis en corbeille via `/duplicates/delete` ou fichier partagé), et perte définitive en base de toutes les versions secondaires / parties d'un film restauré depuis `/maintenance`.
- **Correctif recommandé** : Extraire `restore_trash_item` et `empty_trash` dans un service partagé, appelé par `library/trash.py` et `maintenance.py`.
- **Test de non-régression** : `test_p4_maintenance_trash_versions_and_active.py`.

#### C5 — XSS réfléchi (HTML non échappé) sur les recherches par ID externe, `play-status` et `anomalies_*` · Critique · CONFIRMÉ
- **Origine** : Préexistant sur les routes touchées par `32f654b` / `13428b1` (`search-id`) et `validation.py` / `workflow.py`.
- **Localisation** : `src/web/routes/validation.py:296-368`, `:479-484` ; `src/web/routes/library/reassociate.py:435-440`, `:732-737` ; `src/web/routes/workflow.py:590-592`, `:639-641`.
- **Constat** :
  - `GET /validation/{pending_id}/search-id`, `GET /library/movies/{id}/reassociate/search-id` et `GET /library/series/{id}/reassociate/search-id` interpolent `id_type` et `id_value` bruts dans `HTMLResponse` : `f"Aucun résultat pour {id_type.upper()} ID : <strong>{id_value}</strong>"`.
  - `play_pending` / `play_status_pending` (`validation.py:296-368`) interpolent `pending_id: str` brut dans `hx-get` / `hx-post`.
  - `anomalies_accept` / `anomalies_trash` (`workflow.py:590, 639`) interpolent `group.series_title` brut dans `HTMLResponse`.
- **Preuve** : `test_p5_xss_search_by_id.py` (2 échecs : `<img src=x onerror=alert(1)>` réfléchi tel quel dans la réponse HTML des deux routes).
- **Impact** : Exécution arbitraire de JS dans l'origine CineOrg. Ouvert depuis le navigateur de la machine maître (en l'absence de CSP/CSRF), permet de contourner `is_master_request` (ex. `fetch('/library/trash/empty', {method:'POST'})`) — critique en vue du futur partage Tailscale.
- **Correctif recommandé** : Échapper systématiquement via `html.escape(..., quote=True)` (ou rendre via template Jinja2 auto-échappé), typer `pending_id: int`, et contraindre `id_type` à `Literal["tmdb", "tvdb", "imdb"]`.
- **Test de non-régression** : `test_p5_xss_search_by_id.py`.

---

### Constats Majeurs

#### M1 — `GET /maintenance/check` supprime silencieusement les symlinks cassés de versions secondaires (sans contrôle machine maître) · Majeur · CONFIRMÉ
- **Origine** : Préexistant aggravé par `dc167bc` (`feat/movie-versions`).
- **Localisation** : `src/web/routes/maintenance.py:350-446`.
- **Constat** : `_stale_key` réduit tout film à `titre|année` sans résolution/codec/partie. Si un film multi-versions (ex. 2160p + 1080p) ou multi-parties a un symlink cassé sur une version pendant que l'autre est valide, `GET /maintenance/check` exécute `issue.path.unlink()` (`:435`) silencieusement — dans une requête `GET` de diagnostic dépourvue de garde `is_master_request`.
- **Correctif recommandé** : Retirer tout `unlink()` du `GET` de diagnostic (déplacer dans une action `POST` explicite protégée par `is_master_request`), et ne jamais qualifier de « séquelle » un symlink appartenant à un film multi-versions ou multi-parties.

#### M2 — Vérification par le générique : faux positifs romains et court-circuit `by_year` sur les copyrights de restauration/doublage · Majeur · CONFIRMÉ
- **Origine** : Nouveau code `913abfd` (`feat/verif-generique`).
- **Localisation** : `src/services/credits_analyzer.py:43-44`, `:154-155`, `:265-336`, `:524`.
- **Constat** :
  1. `_ROMAN_RE = r"\bM[CDLXVIM]{2,}\b"` + `_roman_to_int` ne valident pas la grammaire romaine canonique : des sigles/mots courants sur une ligne de copyright deviennent des années `[1900, 2027]` (`MIMI` → `2000`, `MVM` → `1995`, `MIM` → `1999`, `MXM` → `1990`, `MCM` → `1900`).
  2. `decide_movie` prend `max(copyright_years(lines))` (`:324`) et `verdict.is_strong` retourne `True` dès `by_year=True` (`:154-155`). Dès `last_minute` (où figurent justement les cartons récents de restauration/distribution/doublage), l'analyse **s'arrête sans jamais lire le casting** et recommande le remake récent — le garde-fou « année et casting se contredisent » (`:330-332`) ne peut pas se déclencher.
  3. Les lignes de frames concurrentes sont concaténées à plat dans `lines` (`:524`), permettant à `zip(texts, texts[1:])` (`:196, :281`) de coller la fin d'une frame au début d'une autre sans rapport.
- **Preuve** : `test_p6_credits_roman_and_restoration_year.py` (4 échecs : `copyright_years('© 1978 MIMI PRODUCTIONS') -> [1978, 2000]`, `MVM -> [1985, 1995]`, `MXM -> [1982, 1990]`, et `decide_movie(['RESTORATION © 2011 STUDIOCANAL']) -> recommended=2011, by_year=True, is_strong=True`).
- **Correctif recommandé** : Valider la grammaire romaine stricte (`M{1,2}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})`), grouper les lignes par frame, ignorer les copyrights de doublage/restauration, et ne pas court-circuiter avant lecture d'une zone de casting quand plusieurs homonymes ont un casting disponible.

#### M3 — `CreditsReader` : ordre des zones (`opening` consomme les 90 s avant `end`/`before_end`) + charge CPU/RAM · Majeur · CONFIRMÉ
- **Origine** : Nouveau code `60df106` (`fix/generique-ouverture`).
- **Localisation** : `src/services/credits_analyzer.py:54-64`, `:458-525`, `:624-636`.
- **Constat** : `_MOVIE_ZONES` et `_SERIES_ZONES` exécutent `opening` **avant** `end`, `before_dubbing` et `before_end`. `opening` sonde jusqu'à 90 frames avec le filtre lourd `_TITLE_CARD` (`boxblur=20:2` + `blend`) puis jusqu'à 240 frames supplémentaires (`_OPENING_MAX_FRAMES = 240`) sur un budget unique de `_FILE_TIMEOUT = 90.0` s. Sur du 1080p/4K H.265, `opening` peut épuiser le timeout avant que `end`/`before_end` ne soient lus. De plus, `_MAX_FFMPEG = 8` (sans `-threads`) + `_MAX_TESSERACT = 16` + mise en mémoire simultanée des séquences PNG (`_read_sequence`) provoquent de forts pics CPU/RAM. Sur vidéo ≤ 300 s, `limit <= 0` (`:460`) saute totalement `opening`.
- **Correctif recommandé** : Lire `end` (et `before_dubbing`) avant `opening` (ou réserver un budget de temps dédié à `opening`), passer `-threads 1`/`2` à `ffmpeg`, et borner le nombre de PNG tamponnés en mémoire.

#### M4 — Conditions de course sur `app.state` (lot périmé rangé, tâches concurrentes non verrouillées, shutdown) · Majeur · CONFIRMÉ
- **Origine** : Nouveau code `feat/import-ecran-unique`, `feat/detecteur-decoupage`, `feat/verif-generique-import`.
- **Localisation** : `src/web/routes/import_.py:203-387`, `src/web/routes/transfer.py:1380-1383`, `:1504-1523`, `src/web/routes/workflow.py:525-643`, `src/web/app.py:48-68`.
- **Constat** :
  1. `import_store` ignore le booléen `preparing` retourné par `_current_view(request)` et `_busy_message` ignore `batch_prepare_task` et `credits_checks.running` : un rangement peut démarrer **sur un ancien lot périmé** en parallèle de `batch_prepare_task`, ou déplacer un fichier pendant que `ffmpeg` lit son générique.
  2. `ensure_batch_fresh` (`transfer.py:1380`) omet `"split_progress"` : recharger `/import` pendant une fusion reconstruit le lot sur un état DB intermédiaire.
  3. Les routes mutantes (`import_choose`, `ignore`, `change`, `duplicate`, `/workflow/anomalies/*`) ne vérifient pas `_busy_message` : pendant un `ffmpeg` de fusion, une mutation laisse `run_split` appliquer son snapshot `PendingValidation` périmé.
  4. `anomalies_accept` appelle `mark_batch_stale` **avant** la boucle `validate_candidate` (`workflow.py:547` vs `:572-584`) et ne rafraîchit pas `#import-sidebar` / `#import-footer` en OOB.
  5. Au shutdown (`app.py:48-68`), aucune tâche de fond (`transfer_task`, `workflow_task`, `batch_prepare_task`, `split_task`, `credits_task`) n'est annulée avant la fermeture des clients API/cache.
- **Correctif recommandé** : Unifier la garde d'occupation (`transfer_progress`, `workflow_progress`, `split_progress`, `batch_prepare_task`, `credits_checks.running`), refuser `/import/store` si `preparing` est vrai, recharger les pendings depuis la DB dans `validate_season`, déplacer `mark_batch_stale` après la boucle dans `anomalies_accept`, et annuler les tâches dans `lifespan`.

#### M5 — Deadlock SSE sur timeout de conflit + fuites `EventSource` côté navigateur · Majeur · CONFIRMÉ
- **Origine** : Aggravé par `feat/import-ecran-unique`.
- **Localisation** : `src/web/routes/transfer.py:871-879`, `:1076-1086`, `:1416-1445` ; `src/web/routes/workflow.py:404-425` ; `src/web/templates/import/_scan_progress.html:54,114-132` ; `src/web/templates/import/_store_progress.html:38,174-192`.
- **Constat** : Sur `TimeoutError` (1800 s) dans `_run_web_transfer`, `conflict_choice = "skip"` est posé sans appeler `progress.conflict_event.set()`. `transfer_progress_sse` reste bloqué indéfiniment sur `await progress.conflict_event.wait()` (`:1422`) sans jamais émettre `event: complete`. De plus, aucune boucle SSE ne teste `await request.is_disconnected()`, et les scripts HTMX ne ferment pas `EventSource` sur `htmx:beforeCleanupElement` (si l'utilisateur navigue ailleurs, `complete` écrase ensuite `#import-main`).
- **Correctif recommandé** : Appeler `progress.conflict_event.set()` dans le `except TimeoutError` et le `finally`, tester `request.is_disconnected()` (avec `wait_for` court), et fermer `es` sur `htmx:beforeCleanupElement`.

#### M6 — Boucle infinie de polling (`every 1s`) et fichiers bloqués dans « En préparation » · Majeur · CONFIRMÉ
- **Origine** : Nouveau code `feat/import-ecran-unique` (`2f2c3cf` / `2bac914`).
- **Localisation** : `src/web/routes/import_.py:108`, `src/web/templates/import/_overview.html:2`, `src/adapters/cli/batch_builder.py:561-624`.
- **Constat** : Si `build_transfers_batch` écarte un fichier `VALIDATED` par `continue` sans exception (ex. série `tmdb_tv` sans `tvdb_id`, candidat absent, `source_path is None`), la tâche termine sans `prepare_error` mais l'élément reste dans `view.preparing`. La condition `"preparing": preparing or (view.counts["preparing"] > 0 and not prepare_error)` reste `True` en permanence → polling `GET /import/overview` chaque seconde à l'infini, spinner bloqué et aucun bouton « Changer ».
- **Correctif recommandé** : Ne poser `preparing=True` que si `batch_prepare_task` tourne ou `transfer_batch_stale` est `True` ; exposer les éléments écartés avec leur motif et un bouton « Changer ».

#### M7 — Décision par casting (`_is_shared`, tri TVDB `sort=None`, `without_cast`) et exceptions sous-processus non gérées · Majeur · CONFIRMÉ
- **Origine** : Nouveau code `09b69a2` (`feat/verif-generique`).
- **Localisation** : `src/services/credits_analyzer.py:210-217`, `:251-253`, `:380-418`, `:549` ; `src/adapters/api/tvdb_client.py:354` ; `src/adapters/cli/validation/interactive_loop.py:163-174`.
- **Constat** :
  1. `_is_shared` ne filtre pas les noms rivaux courts/mononymes : un rival portant `"Lee"` masque `"Christopher Lee"` comme « partagé ».
  2. `tvdb_client.py:354` trie par `c.get("sort") or 0` : les figurants `sort=None` passent en position `0` **devant** les acteurs principaux (`sort=1, 2, 3…`), pouvant les évincer du top 15.
  3. `missing_prerequisites()` lance `subprocess.run(["tesseract", "--list-langs"], timeout=10)` sans `try/except (OSError, TimeoutExpired)` à chaque affichage `GET /import/item/{pending_id}` (risque HTTP 500 + spawn systématique) ; `_run()` ne protège pas `process.kill()` contre `ProcessLookupError` ; `interactive_loop.py:169` ne protège pas `verify_by_credits()` contre `OSError`/`FileNotFoundError`.
- **Preuve** : `test_p7_credits_is_shared_and_numeric_title.py` (`_is_shared("Christopher Lee", ["Lee"]) -> True`).
- **Correctif recommandé** : Filtrer `len >= _MIN_NAME_LENGTH and " " in other` (ou `fuzz.ratio`) dans `_is_shared` ; trier avec `c.get("sort") if c.get("sort") is not None else 10**9` ; cacher/protéger `missing_prerequisites()`, `_run()` et l'appel CLI.

#### M8 — Recherche par ID externe (CLI & Web) et titres purement numériques (`1984`, `1923`, `Yellowstone 1923`) · Majeur · CONFIRMÉ
- **Origine** : Modifié dans `32f654b`, `8d6ab0c`, `13428b1`, `6d36270`, `913abfd`.
- **Localisation** : `src/adapters/api/tmdb_client.py:510-530`, `src/adapters/api/tvdb_client.py:217-242`, `src/services/validation.py:166`, `:514-591`, `src/services/credits_analyzer.py:533-535`, `:605`, `src/services/matcher.py:23`.
- **Constat** :
  1. `tmdb_client.find_by_external_id` renvoie toujours `movie_results[0]` avant `tv_results[0]` sans tenir compte de `is_series` ; côté film (`is_series=False`), aucun garde-fou n'empêche d'associer une série `tmdb_tv`/TVDB à un film ; `id_value` n'est ni `.strip()` ni validé avant interpolation dans l'URL API ; les erreurs réseau/HTTP (`httpx.HTTPError`, `RateLimitError`) ne sont pas capturées en CLI/Web.
  2. `tvdb_client.search` applique un filtre dur `item_year != year` (sans tolérance ±1) et cache `[]` 24 h : pour `Yellowstone.1923.S01E01.mkv`, la recherche renvoie `[]` et neutralise le fallback de `pending_factory.filter_by_year`.
  3. Les appels bruts `guessit(name).get("title", "")` (`credits_analyzer.py:534,605`, `validation.py:166`) renvoient `""` sur les titres purement numériques (`1984.mkv`, `1923.S01E01.mkv`), cassant `_candidate_of_year`, `sibling_episodes` et `collect_ambiguous_ids`.
- **Preuve** : `test_p7_credits_is_shared_and_numeric_title.py` (`verify_by_credits('1984.mkv') -> recommended=None, by_year=False, year=1984`).
- **Correctif recommandé** : Passer `prefer_tv=is_series` à `find_by_external_id`, refuser les résultats TV pour un film, valider `id_value` (`^\d+$` / `^tt\d{7,}$`), retirer le filtre dur d'année dans `tvdb_client.search`, et passer par `GuessitFilenameParser` (fallback `str(year)`).

#### M9 — `SeriesRenamer` : désynchronisation DB ↔ disque, écrasement de `final_symlink` et oubli de `EpisodeRemapModel` · Majeur · CONFIRMÉ
- **Origine** : Préexistant aggravé par `793abac` (`fix/series-renamer`) et `365e654` (`episode_remap`).
- **Localisation** : `src/services/series_renamer.py:125-198`, `:285-343`, `src/services/episode_remap.py:50-109`.
- **Constat** :
  1. `_move_series_folders()` exécute `old_dir.rename(new_dir)` **avant** toute vérification de conflit d'épisode ou d'écriture DB. Un `conflict` ou une `SQLAlchemyError` (non capturée par `except OSError`) laisse les dossiers déplacés avec symlinks cassés et chemins DB obsolètes.
  2. `_rename_episode` ne vérifie pas l'existence de `final_symlink` (risque d'écrasement par `os.replace`, accru par le mode `merged`).
  3. `SeriesRenamer` met à jour `HardlinkModel.storage_path` mais pas **`EpisodeRemapModel.storage_path`** (ni `tvdb_id` en ré-association) : `purgeable_part_paths()` bloque définitivement la purge Deluge des parties fusionnées et `drop_stale_remaps()` finit par les supprimer et les ré-importer.
- **Correctif recommandé** : Pré-valider conflits storage **et** symlink avant tout renommage, mettre à jour `EpisodeRemapModel.storage_path`/`tvdb_id`, et rollbacker physiquement sur `(OSError, SQLAlchemyError)`.

#### M10 — Cycle de vie multi-versions incomplet (suppression, doublons, ré-association, réconciliation DB, `keep_both` / `skip`) · Majeur · CONFIRMÉ
- **Origine** : Nouveau code `dc167bc` (`feat/movie-versions`) + `transfer.py` / `transfer_persistence.py`.
- **Localisation** : `src/web/routes/library/delete.py:59-125,190-192`, `src/web/routes/duplicates.py:229-302`, `src/web/routes/library/reassociate.py:70-115`, `src/web/routes/maintenance.py:1351-1459`, `src/services/duplicate_detector.py:370-485`, `src/web/routes/transfer.py:735-780,1092-1171`, `src/services/transfer_persistence.py:115-167`.
- **Constat** :
  1. `_delete_movie_record` et `delete_duplicate` ne suppriment le symlink primaire que via `VideoFileModel` (jamais `movie.symlink_path`, orphelin après `promote_version`), ne purgent pas les `VideoFileModel` des `MovieVersionModel`, et `_movie_is_phantom` ignore `MovieVersionModel`/`MoviePartModel`.
  2. `reassociate.py` (film) et `_run_reconcile_db` (`maintenance.py`) ne mettent pas à jour les symlinks des `MovieVersionModel`.
  3. Pour un film multi-versions à plat, `batch_builder.py:1100` ne conserve que `matches[0]` (ordre arbitraire d'`iterdir()`), `_build_single_file_info` n'appelle pas `_extract_mediainfo` (biaisant le score en faveur de `new`), et `keep_new` ne rappelle pas `ensure_best_primary`.
  4. En `keep_both` film avec collision de nom, `check_conflict` redemande un choix en SSE ; une bascule `keep_new` laisse `movie_version=True` et fait échouer `attach_version` (`est déjà la version par défaut`) ; une 3e version échoue sur le suffixe fixe ` (2)`. En `keep_both` série, l'ancien épisode est sandboxé et écrasé. En `NAME_COLLISION`/`SIMILAR_CONTENT` → `keep_old_trash` (`transfer.py:1092`), `settled.append(transfer)` est omis. En `skip`, `import_state.py:177` classe l'item dans « Prêts » en boucle.
  5. Dans `transfer_persistence.py`, plusieurs `commit()` intermédiaires empêchent un vrai `rollback()` ; en film multi-parties (`is_extra_part=True`), `save()` écrase les métadonnées techniques de la Partie 1 par celles de la Partie 2 ; en `keep_new`, `existing.file_hash` n'est pas remis à `None`.
- **Correctif recommandé** : Regrouper les fichiers plats d'un même `(titre, année)`, générer un suffixe libre `(2)`, `(3)`… sur `keep_both`, ajouter `settled.append` sur `keep_old*`, utiliser `flush()` + commit unique dans `transfer_persistence.py`, et propager `MovieVersionModel` dans `reassociate`/`maintenance`/`delete`.

#### M11 — Détection d'anomalies et de découpage : filtre `s01e01`, contournement après validation manuelle, homonymes sans année, `_outside_season_files` et `split_merger` (`ValueError`) · Majeur · CONFIRMÉ
- **Origine** : Nouveau code `365e654` / `2ab25d4` / `7c5ab4b`.
- **Localisation** : `src/services/anomaly_detector.py:156-265`, `src/services/season_split.py:126-189`, `src/services/split_merger.py:107-114,175-176,234`, `src/services/episode_remap.py:79-143`, `src/services/series_year_folder.py:88-94`.
- **Constat** :
  1. `"s01e01" not in filename.lower()` (`anomaly_detector.py:186`) écarte les épisodes 1 nommés `1x01`, `S1E01`, `S01.E01` → `propose_split` échoue et l'épisode 1 échappe au blocage anti-rangement.
  2. `find_excess_episode_groups` n'inspecte que les `PENDING` (`:156-160, 262`) : valider manuellement les épisodes excédentaires puis rescanner contourne le garde-fou.
  3. Homonymes sans année (*Dark Matter* 2015 vs 2024) : `max(results, ...)` choisit arbitrairement le 1er homonyme, et `_title_similarity` ignore `original_title`.
  4. `_outside_season_files` (`season_split.py:126-141`) n'exclut ni `SAMPLE`/`extras` ni les autres séries dans un dossier à plat.
  5. Dans `split_merger.py`, `_check()` lève `ValueError` sur `len(times) == 1` (`:234`), et `float("N/A")` / `JSONDecodeError` dans `probe_media`/`_video_times` ne sont pas convertis en `MergeError`.
  6. `drop_stale_remaps()` supprime irréversiblement les remaps si le NAS est momentanément démonté (et en CLI ne remet pas en `PENDING` les autres épisodes `VALIDATED`).
  7. `regroup_yearless_links` (`series_year_folder.py:91`) ne protège pas `new_link.unlink()` par `try/except OSError` dans son rollback, violant son contrat « Ne lève jamais ».
- **Preuve** : `test_p8_split_merger_max_empty.py` (2 échecs : `ValueError: max() iterable argument is empty`, et `season_pending_ids détectés : ['2', '3']` sur `Show.1x01.mkv`).
- **Correctif recommandé** : Supprimer le filtre `"s01e01"`, évaluer `excess` sur `PENDING + VALIDATED` non remappés, comparer aussi `original_title`, filtrer `IGNORED_PATTERNS`/titre dans `_outside_season_files`, convertir les erreurs `ffprobe`/`max()` en `MergeError`, vérifier que `storage_dir` est monté avant `drop_stale_remaps`, et protéger le rollback `unlink()`.

#### M12 — Appels bloquants (I/O NAS, SHA-256, MediaInfo, renommages) sur la boucle asyncio FastAPI · Majeur · CONFIRMÉ
- **Origine** : Nouveau code + préexistant aggravé.
- **Localisation** : `src/web/routes/transfer.py:674-1229`, `src/adapters/cli/batch_builder.py:913-1151`, `src/web/routes/library/reassociate.py:931`, `src/web/routes/workflow.py:110`, `src/web/routes/import_.py:81`.
- **Constat** : `_run_web_transfer` (hash SHA-256, copies cross-FS, `_sandbox_existing`, `persist_transfers`), `_detect_duplicates` (`rglob` + MediaInfo), `_rename_series_files` et `drop_stale_remaps` tournent synchronement sur la boucle d'événements FastAPI, gelant toutes les requêtes HTTP et flux SSE pendant les I/O NAS.
- **Correctif recommandé** : Déporter ces appels synchrones dans `await asyncio.to_thread(...)`.

#### M13 — Mutation d'un `DuplicateMatch` partagé en cache dans `batch_builder._detect_duplicates` · Majeur · CONFIRMÉ
- **Origine** : Préexistant touché en `feat/import-ecran-unique`.
- **Localisation** : `src/adapters/cli/batch_builder.py:1082-1178`.
- **Constat** : `seen_titles[cache_key]` partage la même instance mutable `DuplicateMatch` entre tous les épisodes d'une série, et `:1175` mute `match.quality` en place à chaque épisode (tous héritent du score du dernier épisode, et la comparaison s'effectue contre tous les épisodes du dossier série au lieu de l'épisode `SxxExx`).
- **Correctif recommandé** : Cloner `DuplicateMatch` par transfert via `dataclasses.replace`, en restreignant `existing_files` à `new_ep_key`.

#### M14 — Absence de contrôle `is_master_request` sur des mutations disque/DB + filtre acteur cassé sur les noms accentués · Majeur · CONFIRMÉ
- **Origine** : Préexistant mis en lumière par `3029253` (`fix/machine-maitre-ip-locale`) et `aed5ffb` (`search-akas`).
- **Localisation** : `src/web/routes/library/reassociate.py:490,845`, `src/web/routes/library/edit_metadata.py:128`, `src/web/routes/duplicates.py:158-178`, `src/web/routes/library/browse.py:133-137`.
- **Constat** :
  1. `POST /library/{movies,series}/{id}/reassociate`, `POST /library/{type}/{id}/edit` (qui télécharge aussi une URL externe côté serveur via `save_poster_from_url`) et `/duplicates/whitelist-{add,remove}` n'appellent pas `is_master_request(request)`.
  2. `browse.py` filtre `person` par `cast_json.contains(person)` brut alors que `cast_json` est encodé ASCII (`\u00e9` sur 1 839 films en prod, 0 avec `é` brut) : cliquer sur un acteur accentué (ex. *Cécile de France*) renvoie 0 résultat.
- **Correctif recommandé** : Protéger ces mutations par `is_master_request` (403), et compléter le filtre `person` avec `_genre_json_escaped(person)`.

---

### Constats Mineurs

- **m1 — `_prune_queue` (`src/web/routes/workflow.py:358`)** *(préexistant aggravé)* : `delete(VideoFileModel).where(id.not_in(kept_vf_ids))` purge toute la table `video_files` à chaque « Rescanner » même file vide (sans effet immédiat en prod où `video_files` est déjà à 0, mais efface les lignes créées par `ImporterService`). **Correctif** : ne supprimer que les `video_file_id` des `stale` retirés (hors `kept_vf_ids`).
- **m2 — `DownloadGuard` & `ScannerService` (`src/services/download_guard.py:25-86`, `src/services/scanner.py:346-349`)** : `OSError` non attrapée dans `probe_file` si un fichier disparaît pendant le scan ; fichier 0 octet non-MKV déclaré complet (`data == b""`) ; faux négatif sur fichiers en croissance sans préallocation ; `_scan_undersized_in_directory` omet `_is_ignored(path)`.
- **m3 — Validation des paramètres HTTP (`src/web/routes/import_.py:192-309`, `transfer.py:1543-1557`, `validation.py:284-451`)** : `pending_id: str` provoque un HTTP 500 sur chaîne non numérique ; `choice` sur `/import/duplicate` et `/transfer/resolve-conflict` accepte toute chaîne libre.
- **m4 — Chemins relatifs / noms commençant par `-` dans `ffmpeg` / `ffprobe` / `ffconcat` (`src/services/split_merger.py:101,169,203-208,292`, `src/services/credits_analyzer.py:449,495,508`)** : normaliser via `os.path.abspath`, rejeter `\n`/`\r` dans `_concat_list` et préfixer `file:` si besoin.
- **m5 — Cas limites découpage/regroupement (`src/services/split_merger.py:179-185,270`, `season_split.py:24-25`, `episode_remap.py:155-201`, `series_year_folder.py:22`)** : `_video_duration` suppose `start_pts == 0.0` ; `S00` spéciaux non exclus et tolérance ±4 min trop large sur épisodes de 5 min ; `EpisodeRemapModel` jamais purgées après disparition du `source_path` ; `_SEASON_RE` ignore `Season 01` ; `output.exists()` ignore les symlinks cassés.
- **m6 — Cas limites générique & API (`src/services/credits_analyzer.py:100,105,339-355`, `tmdb_client.py:440-475`, `tvdb_client.py:173-177,358`, `interactive_loop.py:31`)** : `_DUBBING_GAP = 45s` trop court face à >45 s de cartons non latins ; `get_tv_credit_names` utilise `credits` (dernière saison) au lieu d'`aggregate_credits` ; castings vides cachés 7 jours ; `IMDB_PATTERN` limité à 8 chiffres (`tt\d{7,8}`) ; `validation.py:37` rate `S1E01`/`S01E100`/`1x01` ; refresh JWT TVDB concurrent sur 401.
- **m7 — `player.py` & `movie_versions.py` (`src/web/routes/library/player.py:49-60,256-260`, `src/services/movie_versions.py:79-89,160-180`)** : `"series"` absent de `_VALID_ENTITY_TYPES` (bouton restauré en `/library/movie/{id}/play` → 404) ; style compact perdu après lecture de la version par défaut ; `retire_file` (inutilisé) fait `relative_to` sans `.resolve()` ; pas d'index `UNIQUE(movie_id, file_path)` sur `movie_versions`.
- **m8 — Recherche AKAs & `LIKE` (`src/web/routes/library/helpers.py:74-164`, `browse.py:100,358-462`, `models.py`)** : jokers `%`/`_` non échappés (`q="100%"` retourne les 5 908 films et pollue les badges d'alias) ; ligatures `œ`/`æ` non dépliées sur `imdb_akas` ; `q="   "` déclenche `EXISTS` ; 7 scans complets de dropdowns par frappe HTMX ; `json.loads` sans `try/except` dans les propriétés `models.py`.
- **m9 — `is_master_request` & templates bibliothèque (`src/web/deps.py:48-64`, `movie_detail.html:111-117`, `_detail_poster_actions.html:38-43`)** : `uvicorn.run` garde `proxy_headers=True` par défaut et ne normalise pas `::ffff:127.0.0.1` via `ipaddress` ; `codec_audio` (`DD+`) sans `| urlencode` dans `movie_detail.html` ; bouton « Supprimer la fiche » fantôme visible sur clients distants.
- **m10 — `send_back_pending`, scan incrémental & normalisation doublons (`transfer.py:1517-1521`, `workflow.py:213-233,317-339`, `duplicate_detector.py:53-70,548-550`)** : `send_back_pending` ne compare pas `source` (`tmdb` vs `tvdb`) ; `collect_ambiguous_ids` / `collect_season_remap_ids` ignorent `list_validated()` ; `_split_queue` ne compare pas `size_bytes` ; `_normalize_title` laisse `l'` collé (`L'Avare` → `lavare`) ; `_collect_existing_episodes` ignore la fin de plage `S01E01-E02`.

---

### Constats Info

- **I1 — Formatage et lint** : 10 fichiers modifiés nécessitent `ruff format` (`batch_builder.py`, `candidate_display.py`, `interactive_loop.py`, `anomaly_detector.py`, `matcher.py`, `renamer.py`, `scan_step.py`, `duplicates.py`, `detail.py`, `reassociate.py`) et 10 erreurs `ruff check` préexistantes subsistent sur les fichiers touchés.
- **I2 — Pièces jointes MKV (polices ASS/SSA)** : `split_merger.py:287-293` omet `-map 0:t?`, perdant silencieusement les polices embarquées lors d'une fusion de saison.
- **I3 — Code mort & détails UI** : `toggleResultTooltip` résiduel dans `base.html:212-231` ; raccourcis `1..9` actifs quand `#poster-lightbox` ou `#confirm-dialog-overlay` est ouvert (`import/index.html:42-53`) ; libellé `· N ép.` affiché aussi pour les films multi-parties/multi-versions (`_overview.html:60`, `_sidebar.html:55`) ; `CreditsChecks.done` jamais purgé après validation/rejet.
- **I4 — `SeriesRenamer` & `VideoFileModel`** : `SeriesRenamer` met à jour `EpisodeModel` et `HardlinkModel` mais pas `VideoFileModel.path`/`symlink_path`.

---

## 5. Pistes écartées

- **Usurpation de `is_master_request` depuis un poste LAN distant via `Host` / `X-Forwarded-For`** : écarté en accès direct uvicorn (`scope["client"]` et `scope["server"]` viennent de `getpeername()` / `getsockname()` ; la réserve ne vaut que si un reverse proxy tourne sur `127.0.0.1`, cf. `m9`).
- **Corruption des hardlinks Deluge lors de la fusion de saison** : écarté. `merge_parts` lit les parties en lecture seule, écrit dans un nouveau fichier `.FUSION.mkv`, et `settle_merged_file` vérifie `os.path.samefile` avant de retirer le lien du fichier fusionné.
- **Crash FK sur la suppression d'un film multi-versions via `library/delete.py` ou `duplicates.py`** : écarté. Les deux chemins suppriment les `MovieVersionModel` + `flush()` avant `session.delete(movie)`.
- **Path traversal HTTP sur `/import/item/{pending_id}/credits`** : écarté. Le chemin vidéo provient uniquement de SQLite et `sibling_episodes` ne lit qu'un niveau (`path.parent.iterdir()`).
- **Injection SQL sur la recherche AKAs IMDb** : écarté. Toutes les requêtes utilisent des `bindparam` SQLAlchemy (seul l'échappement des jokers `LIKE` `%`/`_` manque, cf. `m8`).
- **Suppression d'année légitime par `_strip_year_suffix` (`tvdb_client.py`)** : écarté. Seul le suffixe exact ` ({year})` correspondant à l'année de la série est retiré.
- **Régressions de routage après la refonte `/import`** : écarté. Toutes les anciennes pages redirigent en `303` et les sous-routes utilisées par HTMX sont en place.

---

## 6. Plan de remédiation suggéré

1. **Lot 1 — Intégrité des données & sécurité critique** : **C1**, **C2**, **C3**, **C4** + **M1**, **C5**.
2. **Lot 2 — Fiabilité Générique, Import & Découpage** : **M2**, **M3**, **M7**, **M4**, **M5**, **M6**, **M8**, **M11**.
3. **Lot 3 — Multi-versions, Renommage, Performance & Durcissement** : **M9**, **M10**, **M12**, **M13**, **M14**, **m1 à m10**, **I1**.

---

## 7. Droit de réponse de l'auteur (à remplir par Claude — IA A)

| ID | Réponse (ACCEPTÉ / CONTESTÉ / PRÉCISÉ) | Argument ou preuve | Commit du correctif |
|---|---|---|---|
| C1 | ACCEPTÉ | `persist_transfers` ne reçoit plus que les transferts réellement effectués. `test_p1` passe ; repris dans `web/test_audit_keep_old_record.py`. | 56c5dd5, 161692d |
| C2 | ACCEPTÉ | États sans issue mémorisés. `test_p2` passe ; 48 fichiers pour 33 épisodes testés dans la suite (`test_audit_minor_services.py`). | 658ff50, 161692d |
| C3 | PRÉCISÉ | Défaut réel : le groupe n'est retiré qu'après la validation complète, et un échec impose un nouveau scan avant tout rangement. Pas de session unique : la fusion elle-même prend des minutes et ne peut pas être annulée par la base ; la sûreté vient du blocage conservé. `test_p3` passe. | eeeebc7 |
| C4 | ACCEPTÉ | Restauration et vidage dans `trash_service.py`, partagés par les deux pages. `test_p4` passe ; repris dans `web/test_audit_maintenance_trash.py`. | 4796a9e, 161692d |
| C5 | ACCEPTÉ | Valeurs échappées, `id_type` et identifiants contrôlés. `test_p5` passe ; `web/test_audit_html_escape.py`. | 745249f |
| M1 | ACCEPTÉ | Le diagnostic ne supprime plus rien ; la suppression passe par l'action POST réservée à la machine maître et épargne versions et parties. `web/test_maintenance_check_stale.py`. | 59cd83e |
| M2 | PRÉCISÉ | Chiffres romains stricts et copyrights de réédition écartés ; `test_p6` passe. L'arrêt sur l'année est conservé quand elle désigne un seul candidat : rien n'est validé sans l'utilisateur, et le banc d'essai du projet (119 films) donnait 109 bonnes réponses et aucune erreur. Ce banc n'a pas été relancé après le correctif. | 38241e4 |
| M3 | PRÉCISÉ | Accepté : le début ne consomme plus que 60 % du temps, la fin est toujours lue. Contesté : l'ordre « début puis fin » a été mesuré et retenu (`docs/superpowers/specs/2026-12-26-verification-generique-design.md`). La charge mémoire n'est pas chiffrée dans le constat et je ne l'ai pas mesurée : pas de changement sur `-threads` ni sur le tampon. | 0977438 |
| M4 | PRÉCISÉ | Garde d'occupation unique, `store` refusé pendant une préparation, saison relue en base, tâches arrêtées proprement (le fichier en cours est terminé et enregistré). L'arbitrage reste permis pendant un rangement : le lot rangé est figé, et c'est un usage voulu. `web/test_audit_import_concurrency.py`. | e34a038 |
| M5 | ACCEPTÉ | Délai dépassé = conflit passé, déconnexion détectée, `EventSource` fermé au remplacement de la page. `web/test_audit_transfer_sse.py`. | beff091 |
| M6 | ACCEPTÉ | Section « Écartés du rangement » avec raison et bouton « Changer » ; plus d'interrogation sans fin. `web/test_audit_import_skipped.py`. | 10a2b7f |
| M7 | PRÉCISÉ | Noms partagés, tri TVDB sans rang et pannes de Tesseract traités ; `test_p7` passe. `missing_prerequisites()` est protégé mais pas mis en cache : installer Tesseract doit suffire, sans redémarrage. | 0977438 |
| M8 | PRÉCISÉ | Titres numériques, contrôle des identifiants et refus d'une série pour un film ; `test_p7` passe. Le filtre d'année TVDB n'est pas supprimé mais assoupli à ± 1 an, avec une seconde recherche sans année plafonnée à 50 % : elle laisse l'arbitrage à l'utilisateur au lieu de valider un homonyme. `services/test_audit_numeric_titles_and_ids.py`. | d010226 |
| M9 | ACCEPTÉ | Conflits vérifiés avant tout renommage, base écrite avant le disque, retour arrière complet, redécoupages suivis. `test_series_renamer.py`. | 190cf8d |
| M10 | PRÉCISÉ | Versions suivies de la détection à la suppression, suffixes « (2) », « (3) », enregistrement en une seule transaction. Deux points voulus : « passer » laisse le fichier dans « Prêts », et « garder les deux » isole l'ancien épisode d'une série (documenté) ; seul l'écrasement était un défaut. `web/test_audit_movie_versions_lifecycle.py`. | 39990a0 |
| M11 | PRÉCISÉ | Tous les points web corrigés ; `test_p8` passe, `services/test_audit_split_detection.py`. Avec `process`, remettre les fichiers en attente n'a pas d'objet : la commande vide la file au début de chaque passage. | 252a15b, edaec29 |
| M12 | PRÉCISÉ | Hash, déplacements, mediainfo, renommages et écritures passés hors de la boucle. Restent quelques `stat` sur les téléchargements dans `_duplicate_entries` (`import_.py`). `web/test_audit_transfer_non_blocking.py`. | 8298cf9 |
| M13 | ACCEPTÉ | Copie par transfert, comparaison au fichier du même épisode. `services/test_audit_duplicate_per_episode.py`. | 10a2b7f |
| M14 | ACCEPTÉ | 403 hors machine maître sur la ré-association, l'édition et la liste des doublons ignorés, boutons masqués ; acteurs accentués retrouvés. `web/test_audit_master_and_person.py`. | 38662ab, 5db3aaa |
| m1 | ACCEPTÉ | Seuls les fichiers des entrées retirées sont supprimés. | 78a3f3a |
| m2 | PRÉCISÉ | Fichier disparu, vide ou déjà réuni traité. Un fichier qui grandit sans préallocation, hors Deluge, reste indiscernable d'un fichier complet par son seul contenu. | 57a4023 |
| m3 | ACCEPTÉ | Identifiant non numérique : plus de 500. `choice` limité aux cinq réponses connues (422 sinon). | 745249f, 78a3f3a |
| m4 | ACCEPTÉ | Chemins absolus préfixés `file:`, retours à la ligne refusés. | 7653524 |
| m5 | ACCEPTÉ | Horloge de départ prise en compte (test réel sur deux `.ts` décalés de 30 s), saison 0 exclue, tolérance réduite sur les épisodes très courts, redécoupages oubliés quand toute la saison a disparu, `Season 01` et liens cassés reconnus. | 7653524 |
| m6 | PRÉCISÉ | Casting de toutes les saisons, casting vide non mis en cache, `S1E01`/`S01E100`/`1x01`, renouvellement unique du jeton ; IMDb traité avec M8. `_DUBBING_GAP` inchangé : trop court, il fait manquer une lecture, jamais une mauvaise recommandation ; l'allonger demanderait de relancer le banc d'essai. | 38192a0, d010226 |
| m7 | ACCEPTÉ | Séries reconnues, icône compacte rétablie en CSS, chemins résolus, index unique (la base réelle n'a aucun doublon). | c47b411 |
| m8 | PRÉCISÉ | `%`, `_`, ligatures, espaces et JSON abîmé corrigés. Contesté : les huit lectures des listes déroulantes prennent 9 à 11 ms au total sur la base réelle, pas de changement. En contrepartie, la recherche de films passe d'environ 50 à 80–120 ms. | 54fed1b, c47b411, 97bf1c2 |
| m9 | PRÉCISÉ | Adresses `::ffff:` normalisées, liens encodés, bouton masqué. Contesté : retirer `proxy_headers` ferait passer tout visiteur d'un relais local pour la machine maître (`2026-12-26-preuves/reponse_m9_proxy_headers.py`). | 97bf1c2, 38662ab |
| m10 | PRÉCISÉ | Source comparée, homonymes évalués avec les fichiers validés, taille comparée, article élidé et plages d'épisodes reconnus. `collect_season_remap_ids` n'est pas étendu : il juge chaque fichier seul, et un fichier validé a déjà eu ce contrôle ou un choix de l'utilisateur. | 78a3f3a |
| I1 | ACCEPTÉ | `ruff check` et `ruff format --check` propres sur les fichiers cités et touchés ; le reste du dépôt garde sa dette. | 80090cc |
| I2 | PRÉCISÉ | Polices conservées, mais `-map 0:t?` sur la liste de jonction n'en transmet aucune (essai : code retour 0, aucune pièce jointe) : elles sont reprises des fichiers d'origine, une fois par nom (test réel). | 7653524 |
| I3 | ACCEPTÉ | Code mort retiré, raccourcis neutralisés sous une fenêtre, « N fichiers » pour un film, anciens résultats oubliés. | 6ccca90 |
| I4 | ACCEPTÉ | `VideoFileModel` suit le renommage. | 190cf8d |

---

### 7.1 Réponse aux constats du round 2 (Claude — IA A, round 3)

| ID | Réponse (ACCEPTÉ / CONTESTÉ / PRÉCISÉ) | Argument ou preuve | Commit du correctif |
|---|---|---|---|
| M15 | ACCEPTÉ | Reproduit. Le ménage se fait après l'enregistrement, sans retour en arrière ; un lien impossible à rétablir est journalisé et n'arrête plus les autres ; lien et identifiant TVDB suivent même sans renommage. `test_p9` passe ; trois tests dans `test_series_renamer.py`. | bafa214 |
| m11 | ACCEPTÉ | Reproduit. `_` accepté devant l'épisode, `_1920x1080` toujours refusé. `test_p10` passe ; `web/test_audit_minor_web.py`. | 1a2308c |
| Remarques M1, M8, M14 | ACCEPTÉ | Erreurs de réparation affichées même sans réparation ; `filename_title` lit « Spider-Noir » et non « Noir » (codec AV1) ; bouton corbeille des doublons masqué hors machine maître. Le `GET` SSE de réparation reste inchangé (jugé acceptable par l'auditeur). | 973223c |

---

## 8. Contre-vérification (à remplir par Gemini — IA B, round 2)

Contre-vérification faite par Gemini (IA B) le 2026-12-26, sur la branche `fix/audit-gemini-2026-12-26` @ `d82ade0` (29 commits depuis `535cbc0`, 98 fichiers, +4 009/−1 072).

**Contrôles relancés**
- `uv run --extra dev pytest -q --tb=short` : **2 277 passed, 3 warnings** (contre 2 155 sur `021f876`, soit +122 nouveaux tests).
- `ruff check` et `ruff format --check` sur les 80 fichiers Python touchés dans `535cbc0..d82ade0` : **0 erreur, 80 files already formatted**.
- Scripts de preuve du round 1 (`test_p1` à `test_p8`) : **15/15 passed en 0,58 s** (contre 15 failed sur `021f876`).
- Contre-preuve `m9` (`reponse_m9_proxy_headers.py`) : confirmée (`proxy_headers=True → False`, `proxy_headers=False → True`).
- Nouvelles preuves du round 2 (`test_p9` et `test_p10`) : **4 failed en 0,32 s** (2 régressions reproduites). Sorties brutes ajoutées dans `docs/audits/2026-12-26-preuves/sorties.txt`.

| ID | Verdict | Vérification effectuée |
|---|---|---|
| C1 | **CLOS** | `transfer.py:665-694,1301-1310` : `transferred` n'est alimenté que dans `_record_transfer` sur `result.success`. Tous les chemins (`keep_new`, `keep_both`, `NAME_COLLISION`, multi-parties) sont cohérents ; `keep_old`/`skip`/`DUPLICATE`/sandbox bloqué ne persistent plus rien. `test_p1` passe. |
| C2 | **CLOS** | `season_split.py:100-130` : mémoïsation `dead: set[tuple[int, int]]` vérifiée y compris pour `limit > 1` (`dead.add(state)` uniquement si `found_before < limit` et aucune solution trouvée dans le sous-arbre → aucune perte de solution, complexité $O(\text{limit} \cdot N^2)$). `test_p2` passe en `0,000 s`. |
| C3 | **CLOS** *(PRÉCISÉ validé)* | `split_apply.py:119-136` lit `stat`/`media_info` et recharge les pendings avant toute écriture ; `web/season_split.py:41-96` ne retire `group` qu'après succès complet et pose `workflow.error` en cas d'échec après `record_remaps` (imposant un rescan). `test_p3` passe. |
| C4 | **CLOS** | `src/services/trash_service.py` factorise restauration et vidage pour `library/trash.py` et `maintenance.py` : `flush()` FK respectés, `_movie_versions`/`_movie_parts` restaurés, `active_paths` vérifié sur les 4 tables. `test_p4` passe. |
| C5 | **CLOS** | `ExternalIdType = Literal["tmdb", "tvdb", "imdb"]`, `html.escape` dans `validation.py` / `reassociate.py` / `workflow.py`, `quote(pending_id, safe="")` dans `play_pending` / `play_status_pending`. `test_p5` passe. |
| M1 | **CLOS** | `GET /maintenance/check` ne fait plus aucun `unlink()` ; `_known_symlinks()` protège `MovieModel`, `MovieVersionModel`, `MoviePartModel`, `EpisodeModel` ; suppression déplacée dans `fix-symlinks` (protégé `is_master_request`). *(Note factuelle : la route reste un `GET` SSE et non un `POST`, acceptable sur LAN ; dans `_check_fix_results.html`, `result.errors` reste dans le `else` si seuls des `stale` échouent.)* |
| M2 | **CLOS** *(PRÉCISÉ validé)* | `_ROMAN_RE` canonique (`(?=[MDCLXVI]{3})`), `_REISSUE_RE`, `FRAME_BREAK = "\f"`, et surtout `unsure_year` qui neutralise `is_strong` dès qu'un rival plus ancien a un casting connu et que le candidat récent n'a aucun nom exclusif. `test_p6` passe (4/4). |
| M3 | **CLOS** *(PRÉCISÉ/CONTESTÉ validé)* | Plafond 60 % (`_OPENING_SHARE`) vérifié sous Python 3.12 (`CancelledError` externe non avalé) ; ordre `opening → end` appuyé par les mesures de la spec `2026-12-26-verification-generique-design.md`. |
| M4 | **CLOS** *(PRÉCISÉ validé)* | Garde unifiée `busy_message()` (`transfer`, `workflow`, `split`) + contrôle `credits_checks.running` et `preparing` dans `import_store` ; `ensure_batch_fresh` respecte `split_progress` ; `anomalies_accept` déplace `mark_batch_stale` après la boucle + OOB ; shutdown propre dans `lifespan` (`stop_transfer` puis annulation des 5 tâches). Autoriser l'arbitrage de `PENDING` pendant le rangement du lot figé est cohérent. |
| M5 | **CLOS** | `_wait_for_choice` pose `conflict_event.set()` en `finally:` (y compris `TimeoutError` / `stop_transfer`), boucle SSE 2 s avec `request.is_disconnected()`, `EventSource` fermé sur `htmx:beforeCleanupElement`. |
| M6 | **CLOS** | `batch_builder.py` collecte `skipped[pending.id]`, `preparing` ne reste plus bloqué à `True`, `_overview.html` affiche « Écartés du rangement » + bouton « Changer ». |
| M7 | **CLOS** *(PRÉCISÉ validé)* | `_is_shared` réutilise `_is_searchable`, tri TVDB `sort=None → inf`, `missing_prerequisites()` protégé par `(OSError, TimeoutExpired)` (non caché pour détection immédiate post-install : pertinent), `suppress(ProcessLookupError)` dans `_run()`, `OSError` capturée en CLI. `test_p7` passe. |
| M8 | **CLOS** *(PRÉCISÉ validé)* | Titres numériques (`1984`, `1923`…), validation stricte ASCII `id_value`, refus série pour un film, erreurs `HTTPError`/`RateLimitError` gérées, et tolérance ±1 TVDB + fallback 50 % pertinent. `test_p7` passe. *(Remarque mineure : `filename_title` utilise `guessit` brut sans la règle AV1 de `guessit_parser`.)* |
| M9 | **CLOS** pour les points initiaux | `_apply_folder_moves` flushe et rollbacke dossiers + DB, conflit `symlink_target_exists` vérifié, `_follow_file` suit `HardlinkModel`, `EpisodeRemapModel` et `VideoFileModel`. **Cependant `190cf8d` introduit une régression majeure post-commit : voir M15.** |
| M10 | **CLOS** *(PRÉCISÉ validé)* | `commit=False` sur les repositories (transaction unique par fiche), `forget_video_file` sur `movie`/`parts`/`versions`, `_movie_is_phantom`, ré-association & réconciliation des versions, `_free_names` `(2)`, `(3)`…, `settled.append` sur `keep_old*`, `_drop_replaced_versions` + `_promote_best`. Précisions `skip` et `keep_both` série cohérentes et documentées. |
| M11 | **CLOS** *(PRÉCISÉ validé)* | Tous les points web résolus (`s01e01` retiré, `PENDING + VALIDATED`, homonymes + `original_title`, `_outside_season_files`, `split_merger` `len(times) < 2`/`N/A`, `_is_storage_reachable`, rollback `regroup_yearless_links`). Précision CLI `process` vérifiée (`_cleanup_orphans` vide la file). `test_p8` passe (2/2). |
| M12 | **CLOS** *(PRÉCISÉ validé)* | Hash, déplacements, sandbox, mediainfo, `persist_transfers`, `_detect_duplicates`, `_rename_series_files` et `drop_stale_remaps` déportés dans `asyncio.to_thread` (compatible `check_same_thread=False` + `NullPool`). |
| M13 | **CLOS** | `match = replace(match)` par transfert + `detector.episode_files(match, new_ep_key)` avant `compare_quality`. |
| M14 | **CLOS** | `master_only` (403) sur `reassociate`, `edit_metadata`, `duplicates/whitelist-*`, boutons masqués *(sauf `dup-btn-trash` côté UI, 403 serveur OK)*, filtre `person` accentué via `_genre_json_escaped(..., autoescape=True)`. |
| m1 | **CLOS** | `workflow.py:367-368` ne supprime que les `stale_vf_ids` issus des entrées purgées. |
| m2 | **CLOS** *(PRÉCISÉ validé)* | Fichier 0 octet, `OSError` et `_is_ignored` sur `undersized` corrigés. Limite physique hors Deluge sans préallocation reconnue. |
| m3 | **CLOS** | `isdecimal()` sur `pending_id` (plus de 500) et `DuplicateChoice = Literal[...]` (422). |
| m4 | **CLOS** | `media_url = f"file:{os.path.abspath(path)}"` sur tous les appels `ffmpeg`/`ffprobe` et validation `\n`/`\r` dans `_concat_list`. |
| m5 | **CLOS** | `MediaProbe.start`, exclusion `season == 0`, `TOLERANCE_MAX_RATIO`, purge `gone`, `Season 01` et `os.path.lexists` vérifiés. |
| m6 | **CLOS** pour les points initiaux | `aggregate_credits`, pas de cache sur casting vide, double-checked locking JWT TVDB `rejected=token`, `IMDB_PATTERN` `tt\d{7,}`, précision `_DUBBING_GAP` validée. **Cependant `38192a0` introduit une régression mineure dans `_EPISODE_RE` : voir m11.** |
| m7 | **CLOS** | `"series"` dans `_VALID_ENTITY_TYPES`, CSS compact `.lib-episode-row .play-btn`, `.resolve()` dans `retire_file`, index `ux_movie_versions_file` en modèle + migration `database.py`. |
| m8 | **CLOS** *(CONTESTÉ validé)* | `autoescape=True`, ligatures `_aka_forms`, `.strip()`, `_read_json`. Contestation dropdowns (9–11 ms mesurés) acceptée. |
| m9 | **CLOS** *(CONTESTÉ pleinement validé)* | Normalisation IPv6 `_plain_host`, `| urlencode`, bouton fantôme masqué. Contestation `proxy_headers=True` **pleinement prouvée** par `reponse_m9_proxy_headers.py` (passer à `False` exposerait les routes maître derrière un relais local) : recommandation retirée. |
| m10 | **CLOS** *(PRÉCISÉ validé)* | `_selected_ref(source, id)`, `collect_ambiguous_ids` incluant `list_validated()`, comparaison `size_bytes`, article élidé `l'`/`l’` et plages `S01E01-E03`. Précision `collect_season_remap_ids` justifiée. |
| I1 | **CLOS** | 80/80 fichiers Python du diff conformes (`ruff check` + `ruff format --check`). *(Note : `validate_commands.py`, hors diff, garde 2 erreurs préexistantes.)* |
| I2 | **CLOS** *(PRÉCISÉ validé)* | `_attachment_args` reprend proprement les polices des fichiers sources (dédupliquées par nom) puisque `ffconcat` ne propage pas `-map 0:t?`. Meilleure solution que celle initialement suggérée. |
| I3 | **CLOS** | `toggleResultTooltip` retiré, raccourcis neutralisés sous modale/lightbox, « N fichiers » pour un film, purge `CreditsChecks.done`. |
| I4 | **CLOS** | `VideoFileModel` suivi dans `_follow_file` *(cas résiduel `old == new` rattaché à M15)*. |

### 8.1 Nouveaux constats (round 2 → round 3)

#### M15 — `SeriesRenamer._rename_episode` : désynchronisation DB ↔ disque si `current_symlink.unlink()` échoue après `commit()` · Majeur · CONFIRMÉ
- **Origine** : Régression introduite par `190cf8d` (correctif de M9).
- **Localisation** : `src/services/series_renamer.py:451-465` (et points connexes `:221-222`, `:285`).
- **Constat** :
  1. `self._session.commit()` s'exécute ligne 451, puis `current_symlink.unlink()` ligne 457 **dans le même bloc `try`**. Si ce `unlink()` lève `OSError` (ex. erreur NAS transitoire / permissions), le `except (OSError, SQLAlchemyError)` exécute `self._session.rollback()` (sans effet puisque la transaction est déjà commitée) puis `self._undo_move(...)` ligne 465 qui remet physiquement `final → current` et supprime `final_symlink`. La base reste alors commitée sur le nouveau chemin (inexistant) tandis que le fichier réel est revenu à l'ancien emplacement.
  2. Dans `_apply_folder_moves` (`:285`), `self._retarget_links(...)` dans le bloc `except` n'est pas protégé contre `OSError` : une erreur disque pendant le rollback fait remonter une exception non attrapée au lieu de retourner un message d'erreur.
  3. Dans `_follow_file` (`:221`), `if old == new: return` empêche de mettre à jour `VideoFileModel.symlink_path` et `EpisodeRemapModel.tvdb_id` lorsque seul le symlink change (mode `merged` côté `video/` seul) ou lors d'une ré-association sans renommage du fichier storage.
- **Preuve** : `test_p9_series_renamer_post_commit_unlink.py`. Sur `d82ade0` : `status='error' | db_file.exists=False | db_link.exists=False | old_file.exists=True` (échec).
- **Impact** : Fiche `EpisodeModel` cassée (pointe vers un fichier et un symlink supprimés) sur simple erreur de nettoyage de l'ancien symlink après un renommage pourtant commité.
- **Correctif recommandé** : Sortir le nettoyage post-commit (`current_symlink.unlink()` et `_prune_empty_dir`) du `try` principal dans un `try/except OSError` journalisé sans `_undo_move` ; protéger `_retarget_links` dans le `except` de `_apply_folder_moves` ; retirer le court-circuit `old == new` dans `_follow_file` quand `new_link` ou `series.tvdb_id` doit être propagé.
- **Test de non-régression** : `test_p9_series_renamer_post_commit_unlink.py`.

#### m11 — `_EPISODE_RE` rejette les noms d'épisodes séparés par `_` (`Show_S01E01.mkv`, `Show_1x01.mkv`) · Mineur · CONFIRMÉ
- **Origine** : Régression introduite par `38192a0` (correctif de m6).
- **Localisation** : `src/web/routes/validation.py:74-76`.
- **Constat** : `_EPISODE_RE = re.compile(r"\bS\d{1,2}[ ._-]?E\d{1,3}|\b\d{1,2}x\d{2,3}(?!\d)", re.IGNORECASE)` utilise `\b`, qui ne matche jamais après `_` (car `_` appartient à `\w` en regex Python). Des fichiers comme `Show_S01E01.mkv` (qui étaient reconnus par l'ancien `[Ss]\d{2}[Ee]\d{2}`) et `Show_1x01.mkv` renvoient désormais `False` dans `_is_series([], filename)`.
- **Preuve** : `test_p10_validation_episode_re_underscore.py`. Sur `d82ade0` : `_is_series([], 'Show_S01E01.mkv') -> False`, `Show_S01E01_1080p.mkv -> False`, `Show_1x01.mkv -> False` (3 échecs).
- **Impact** : Sur une release utilisant `_` sans candidat TVDB initial, la recherche manuelle interroge TMDB films au lieu de TVDB séries et la cascade série ignore le fichier.
- **Correctif recommandé** : Remplacer `\b` par `(?<![A-Za-z0-9])`.
- **Test de non-régression** : `test_p10_validation_episode_re_underscore.py`.

### 8.2 Bilan du round 2
- **Clos** : **33/33** constats d'origine (`C1`–`C5`, `M1`–`M14`, `m1`–`m10`, `I1`–`I4` — dont `M9` et `m6` pour leurs points initiaux).
- **Ouverts (régressions du round 2)** : **M15** (majeur, `series_renamer.py`) et **m11** (mineur, `validation.py`), tous deux faciles à corriger de façon chirurgicale avant le merge de `fix/audit-gemini-2026-12-26` dans `master`.

### 8.3 Contre-vérification des réponses du round 3 et clôture (Gemini — IA B)

Contre-vérification faite par Gemini (IA B) le 2026-12-26 sur le SHA `5906d65` (commits `bafa214`, `1a2308c`, `973223c`, `5906d65`).

**Contrôles relancés**
- `uv run --extra dev pytest -q --tb=short` : **2 284 passed, 3 warnings** en 38,21 s (+7 nouveaux tests, +129 depuis `021f876`).
- `ruff check` et `ruff format --check` sur les 7 fichiers Python touchés dans `27541f2..5906d65` : **0 erreur, 7 files already formatted**.
- Ensemble des 10 scripts de preuve (`test_p1` à `test_p10`) : **19/19 passed en 0,58 s**. Sorties brutes ajoutées dans `sorties.txt` (section « Round 3 »).

| ID | Verdict | Vérification effectuée |
|---|---|---|
| M15 | **CLOS** | `bafa214` (`src/services/series_renamer.py`) : le ménage post-commit (`current_symlink.unlink()` + `_prune_empty_dir`) est sorti du bloc `try/except` principal (`:488-501`) dans son propre `try/except OSError` sans `rollback`/`_undo_move` ; `_retarget_links(..., best_effort=True)` (`:283-322`) protège chaque lien au rollback ; le court-circuit `old == new` est retiré de `_follow_file` et propagé aussi sur le chemin `already_canonical` (`:419-427`). `test_p9` passe (`status='renamed'`, DB et disque cohérents) + 3 nouveaux tests dans `test_series_renamer.py`. |
| m11 | **CLOS** | `1a2308c` (`src/web/routes/validation.py:74-76`) : `(?<![A-Za-z0-9])` remplace `\b`. `Show_S01E01.mkv`, `Show_S01E01_1080p.mkv` et `Show_1x01.mkv` retournent `True` tandis que `Alien_1920x1080.mkv` reste `False`. `test_p10` passe (3/3). |
| Remarques M1, M8, M14 | **CLOS** | `973223c` : `{% endif %}` déplacé avant `{% if result.errors %}` dans `_check_fix_results.html`, `filename_title` utilise `_guessit_api` (AV1 → `Spider-Noir`), et `dup-btn-trash` masqué hors machine maître dans `duplicates/_results.html`. |

### 8.4 Bilan final — Audit clos
- **Clos** : **35/35** constats (`C1`–`C5`, `M1`–`M15`, `m1`–`m11`, `I1`–`I4`).
- **Ouverts** : **0**.
- **Verdict** : aucune réserve résiduelle — la branche `fix/audit-gemini-2026-12-26` est prête pour la fusion dans `master`.

---

## Annexes — Scripts de preuve

Dans `docs/audits/2026-12-26-preuves/`, à lancer depuis la racine du dépôt (`uv run --extra dev pytest -q -s docs/audits/2026-12-26-preuves/`). Un échec = constat reproduit :

- `test_p1_keep_old_overwrites_db.py` → **C1**
- `test_p2_solve_split_exponential.py` → **C2**
- `test_p3_split_removes_guard_before_validate.py` → **C3**
- `test_p4_maintenance_trash_versions_and_active.py` → **C4**
- `test_p5_xss_search_by_id.py` → **C5**
- `test_p6_credits_roman_and_restoration_year.py` → **M2**
- `test_p7_credits_is_shared_and_numeric_title.py` → **M7**, **M8**
- `test_p8_split_merger_max_empty.py` → **M11**
- `reponse_m9_proxy_headers.py` → contre-preuve Claude pour **m9** (`proxy_headers=True`)
- `test_p9_series_renamer_post_commit_unlink.py` → **M15** (round 2)
- `test_p10_validation_episode_re_underscore.py` → **m11** (round 2)
- `sorties.txt` : sorties brutes sur `021f876` (`15 failed`), « Round 2 » sur `d82ade0` (`15 passed`, `4 failed`), puis « Round 3 » sur `5906d65` (`19/19 passed`).
