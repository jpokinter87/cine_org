# Plan d'implémentation — Remédiation de l'audit croisé CineOrg

## Objectif

Corriger méthodiquement les failles et bugs avérés ou latents identifiés dans [audit_croise_cineorg.md](file:///home/jp/.gemini/antigravity/brain/d824c494-ef82-49c7-b7f0-4b7f8281bf58/audit_croise_cineorg.md), dans un périmètre calibré pour un **réseau local de confiance** :
1. **Éliminer en priorité tout risque de perte de fichiers vidéo** (sandbox, hardlinks/Deluge, transferts, renommage séries, corbeille).
2. **Assainir la persistance SQLite et stopper les corruptions silencieuses** (fuites de sessions, écrasement de métadonnées, `auto_validator`, `process --dry-run`, multi-parties Jellyfin/Share, `SeriesMergeService`).
3. **Appliquer un durcissement sans friction UX** (échappement shell SSH / apostrophes JS, `.env` atomique sans injection de saut de ligne, masquage des clés API dans `/config`, XSS), tout en **reportant l'authentification lourde** au futur chantier de partage Tailscale.
4. **Corriger les défauts métier à fort impact** (`MediaInfo`, `Renamer`, `Organizer`, `DuplicateDetector`, `TVDB`, `JellyfinSync`, `Cleanup`/`Repair`).

Le chantier est découpé en **3 lots autonomes et testables en TDD**, chacun validé par `uv run --extra dev pytest` et `uv run --extra dev ruff check` avant de passer au suivant (avec commits conventionnels séparés et archivage du plan dans `docs/superpowers/plans/`).

---

## User Review Required

> [!IMPORTANT]
> **1. Périmètre sécurité LAN (sans friction) vs futur chantier Tailscale**
> - **Inclus dans ce plan** : échappement `shlex.quote` + `--` dans `_launch_ssh` et `mpv_watcher.ps1`, rejet `\r\n` + écriture atomique `.env`, masquage `field.masked` dans `/config`, échappement XSS & remplacement `onclick` inline par `data-*` (qui corrige aussi les boutons cassés sur les titres avec apostrophes), et liste blanche d'extensions/validation légère.
> - **Reporté au futur chantier Tailscale** : middleware d'authentification / sessions utilisateur, verrouillage `_LOCAL_HOSTS` sur `/config` ou `/share`, et refonte complète des endpoints SSE `GET` en `POST`+token (sauf suppression de l'`unlink()` silencieux dans `GET /maintenance/check` si souhaité).

> [!WARNING]
> **2. Activation de `PRAGMA foreign_keys = ON` sur la base existante (5,3 Go)**
> Avant d'activer `PRAGMA foreign_keys = ON` sur les connexions SQLite, nous exécuterons un contrôle en lecture seule (`PRAGMA foreign_key_check;`) sur `cineorg.db` pour vérifier qu'aucune ligne orpheline historique (ex. `series_id = 0` issu de `episode_repository.py:78`) ne déclenche d'erreur au runtime. Les PRAGMAs `journal_mode=WAL`, `busy_timeout=30000` et `synchronous=NORMAL` sont, eux, activables immédiatement sans risque.

> [!NOTE]
> **3. Convention `"?" → "..."` en fin de nom dans `renamer.py`**
> `sanitize_for_filesystem()` restaure volontairement `_ELLIPSIS_PLACEHOLDER` en `"..."` après `pathvalidate` (ex. `Qui a tué Roger Rabbit...`). Sur NAS Linux c'est légal, mais sur partage Windows/SMB les points finaux sont interdits. Par défaut, le plan propose de **conserver** `"..."` (pour ne pas casser les tests/fichiers existants) et d'appliquer uniquement le **plafond strict 255 octets UTF-8**, sauf si tu souhaites aussi supprimer les points finaux.

---

## Open Questions

1. Souhaites-tu exécuter les **3 lots dans la foulée** (avec validation tests/ruff entre chaque lot), ou préfères-tu valider **Lot 1 + Lot 2** d'abord et traiter le **Lot 3** dans une session dédiée ?
2. Concernant les 2 bases SQLite parasites présentes dans le dépôt ([src/cineorg.db](file:///home/jp/PythonProject/cine_org/src/cineorg.db) et [src/data/cineorg.db](file:///home/jp/PythonProject/cine_org/src/data/cineorg.db), non suivies par git), confirmes-tu qu'on peut les supprimer après avoir ancré le chemin DB par défaut sur `_PROJECT_ROOT` ?

---

## Architecture cible des corrections

```mermaid
flowchart LR
    L1["Lot 1 : Anti-perte FS & Durcissement LAN"] --> L2["Lot 2 : Persistance SQLite & Bugs Critiques"]
    L2 --> L3["Lot 3 : Précision Métier, APIs & Maintenance"]

    subgraph L1_sub["Lot 1"]
        S1["Sandbox fail-closed + multi-parties"]
        S2["Hardlinks st_nlink + Deluge socket"]
        S3["Transferer rollback + keep_new trash"]
        S4["SeriesRenamer garde-fou Saison"]
        S5["Player shlex + .env atomique + secrets + XSS/apostrophes"]
    end

    subgraph L2_sub["Lot 2"]
        D1["SQLite WAL/timeout + session_scope + imdb stats"]
        D2["Repositories save() complets"]
        D3["auto_validator + dry-run + validate batch"]
        D4["Multi-parties Jellyfin/Share + SeriesMerge + Hash 1-2Mo + Trash"]
    end

    subgraph L3_sub["Lot 3"]
        M1["MediaInfo + Renamer + Organizer + DuplicateDetector"]
        M2["TVDB 401/Lock + Jellyfin NFO/prune + Completeness"]
        M3["Cleanup/Repair/Relink + Async timeouts + Ruff"]
    end
```

---

## Proposed Changes

---

### Lot 1 — Garde-fous anti-perte de données & durcissement sans friction (LAN)

#### [MODIFY] [sandbox_service.py](file:///home/jp/PythonProject/cine_org/src/services/sandbox_service.py)
- **`delete_files()` (lignes 223-251)** :
  - Passer en **fail-closed** : si `self._auditor is None` ou si `_audit(path)` retourne `None`, refuser la suppression (`report.refused.append((path, "audit impossible"))`) au lieu de tomber dans `else: path.unlink()`.
  - Rejeter les dossiers et symlinks avant `unlink()` (`if not path.is_file() or path.is_symlink():` → `report.refused`).
- **`reinject_files()` (lignes 267-314)** :
  - Exiger `path.is_file() and not path.is_symlink()` et `path.resolve() != self._sandbox_dir.resolve()` pour empêcher de déplacer tout `.sandbox/` dans `downloads/`.
  - Nettoyer les dossiers parents vides jusqu'à `self._sandbox_dir` (et non uniquement `self._orphans_dir`) et préserver la structure relative des fichiers `REPLACED_VERSION`.
- **`sandbox_orphans()` (lignes 111-119)** :
  - Appliquer une résolution de collision de nom (suffixe `_1`, `_2`, …) avant `shutil.move` pour ne jamais écraser un fichier déjà isolé dans `sandbox/orphans/`.

#### [MODIFY] [sandbox_audit.py](file:///home/jp/PythonProject/cine_org/src/services/sandbox_audit.py)
- **`_build_index()` (lignes 105-112)** :
  - Indexer `MoviePartModel` en plus de `MovieModel`, en stockant `(year, part_number, file_path)` (`part_number=1` pour `MovieModel`, `part.part_number` pour `MoviePartModel`).
- **`_identify()` & `_find_replacement()` (lignes 158-228)** :
  - Extraire un éventuel numéro de partie (`Partie N`, `Part N`, `CD N`, `Disc N`) sur les films ; exiger la correspondance du `part_number` (sinon ne pas marquer la Partie 2 comme `REPLACED` par la Partie 1).
- **`_living_file()` (lignes 229-240)** :
  - Comparer `candidate.resolve().is_relative_to(self._sandbox_dir.resolve())` et exclure tout fichier partageant le même `(st_dev, st_ino)` que le fichier audité si celui-ci vit encore dans le sandbox.

#### [MODIFY] [hardlink_service.py](file:///home/jp/PythonProject/cine_org/src/services/hardlink_service.py)
- **`_unlink_entry()` (lignes 201-216)** :
  - Avant `os.unlink(download_path)`, vérifier `st = download_path.lstat()` : si `st.st_nlink < 2`, **refuser la suppression**, ajouter une entrée explicite dans `result.blocked` (ou `result.errors`), et ne pas supprimer la ligne DB.
- **`_purge_with_client()` (lignes 127-166)** :
  - Remplacer `by_file: dict[str, TorrentInfo]` par `dict[str, list[TorrentInfo]]` + indexation secondaire par `(st_dev, st_ino)` pour gérer le cross-seeding et les divergences de montage/normalisation NFC.
  - Protéger `path.stat()` dans `_single_copies()` contre `OSError` (un fichier illisible bloque par précaution).
  - Commiter en DB par torrent/entrée traitée au lieu d'un commit unique en fin de boucle.
- **`_remove_residual_files()` (lignes 276-311)** :
  - Restreindre la suppression automatique à une **liste blanche d'extensions résiduelles** (`_RESIDUAL_EXTENSIONS = {".nfo", ".txt", ".jpg", ".jpeg", ".png", ".sfv", ".srr", ".srs", ".srt", ".sub", ".idx", ".ass", ".ssa", ".url"}`) afin de ne jamais effacer un téléchargement `.part`/`.!qB` ou une archive dans un répertoire partagé.

#### [MODIFY] [deluge_client.py](file:///home/jp/PythonProject/cine_org/src/adapters/torrent/deluge_client.py)
- **`_call()` (lignes 34-40)** : fermer systématiquement la connexion RPC dans un `finally: rpc.disconnect()` pour éliminer la fuite de sockets.

#### [MODIFY] [transferer.py](file:///home/jp/PythonProject/cine_org/src/services/transferer.py)
- **`transfer_file()` (lignes 254-283)** :
  - Inverser l'ordre des étapes 2b et 3 : créer le symlink (`create_symlink`) **avant** `_create_seeding_hardlink(original_source, destination)`. Ainsi un échec de symlink déclenche un vrai rollback `atomic_move(destination, source)` sans no-op POSIX et sans ligne `HardlinkModel` orpheline.
  - Dans `_create_symlink_at()` (lignes 403-404), ne supprimer la cible préexistante que si `symlink_path.is_symlink()` (jamais un fichier régulier ou un répertoire).

#### [MODIFY] [transfer.py](file:///home/jp/PythonProject/cine_org/src/web/routes/transfer.py)
- **Ligne 1133** : remplacer `getattr(settings, "trash_dir", Path("/tmp/cineorg_trash"))` par `_get_trash_dir(settings)` (`storage_dir / ".trash"`).
- **Lignes 96, 104** : remplacer les fallbacks `/tmp/cineorg_*` par un répertoire sous `settings.downloads_dir` ou un dossier temporaire dédié privé (`tempfile.gettempdir()` uniquement si `storage_dir` absent).

#### [MODIFY] [series_renamer.py](file:///home/jp/PythonProject/cine_org/src/services/series_renamer.py)
- **`_move_series_folders()` (lignes 136-165)** :
  - Vérifier que `Path(raw).parent.name` matche `^(?:saison|season)\s*\d+` (insensible à la casse) et que `old_dir` n'est pas un répertoire racine/lettre/plage (longueur ≤ 2 ou `A-Z` ou dans `{"TV", "Animation", "Mangas", "Series", "Séries"}`).
  - Pré-vérifier les conflits de renommage d'épisodes/symlinks avant de déplacer le dossier série.
- **`_rename_episode()` (lignes 227-281)** :
  - Ne retourner `already_canonical` que si `final == original` **et** `final_symlink == original_symlink`.
  - Éviter le `FileExistsError` après `unlink` en utilisant un swap atomique de symlink (`temp_link.symlink_to(...)` + `os.replace(temp_link, final_symlink)`).

#### [MODIFY] [player.py](file:///home/jp/PythonProject/cine_org/src/web/routes/library/player.py) & [mpv_watcher.ps1](file:///home/jp/PythonProject/cine_org/mpv_watcher.ps1)
- **`_launch_ssh()` (lignes 78-99)** :
  - Valider `ssh_user` (`^[a-zA-Z0-9._-]+$`) et `ssh_host` (`^[a-zA-Z0-9.-]+$`, ne commençant pas par `-`), ajouter `"--"` avant `user_host`.
  - Échapper `mapped` avec `shlex.quote(mapped)` dans `remote_cmd`.
  - Remplacer `Path("/tmp/mpv_queue.txt")` par un `tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".txt", delete=False)` nettoyé après fin du `scp` (et purger périodiquement les processus terminés de `_active_players` + fermer `proc.stderr`).
- **`_resolve_video_path()` (ligne 39)** : vérifier `path.is_file()` au lieu de `path.exists()`.
- **`mpv_watcher.ps1` (ligne 9)** : rejeter les chemins contenant `"` ou caractères de contrôle et passer `"--"` avant `$path` (`-ArgumentList "--fs", "--", $path`).

#### [MODIFY] [config.py](file:///home/jp/PythonProject/cine_org/src/web/routes/config.py) & [config/index.html](file:///home/jp/PythonProject/cine_org/src/web/templates/config/index.html)
- **`_write_env()` (lignes 214-244)** :
  - Rejeter toute valeur contenant `\r`, `\n` ou `\x00`.
  - Écrire atomiquement via fichier temporaire dans le même répertoire (`chmod 0o600` + `os.replace`).
- **Masquage des secrets (`config.py:169-201`, `config/index.html:89`)** :
  - Ne jamais envoyer la clé brute dans le champ `value` HTML : afficher `field.masked` (ou vide avec placeholder `"Configurée — saisir pour remplacer"`).
- **Rechargement des singletons (`config.py:340`)** :
  - Après `container.config.reset()`, réinitialiser aussi `tmdb_client`, `tvdb_client` et `jellyfin_client` (et inclure `profiles` + `active_profile` lors d'une erreur de validation de formulaire).

#### [MODIFY] Templates & routes XSS / apostrophes
- **Remplacement `onclick` inline → `data-*`** (corrige les boutons cassés sur *L'Enfant*, *C'est arrivé...* et le XSS) :
  - [player_profiles.html](file:///home/jp/PythonProject/cine_org/src/web/templates/config/player_profiles.html#L17-L46)
  - [_batch_tree.html](file:///home/jp/PythonProject/cine_org/src/web/templates/transfer/_batch_tree.html#L68)
  - [_results.html](file:///home/jp/PythonProject/cine_org/src/web/templates/duplicates/_results.html#L119)
  - [list.html](file:///home/jp/PythonProject/cine_org/src/web/templates/validation/list.html#L104)
  - [_grid.html](file:///home/jp/PythonProject/cine_org/src/web/templates/library/_grid.html#L8), [movie_detail.html](file:///home/jp/PythonProject/cine_org/src/web/templates/library/movie_detail.html#L26), [series_detail.html](file:///home/jp/PythonProject/cine_org/src/web/templates/library/series_detail.html#L26)
- **Échappement `escapeHtml()` dans les builders JS SSE** :
  - [workflow/_progress.html](file:///home/jp/PythonProject/cine_org/src/web/templates/workflow/_progress.html#L137-L201) (`tooltipHtml`)
  - [transfer/_progress.html](file:///home/jp/PythonProject/cine_org/src/web/templates/transfer/_progress.html#L94-L271)
  - [maintenance/index.html](file:///home/jp/PythonProject/cine_org/src/web/templates/maintenance/index.html#L296-L564)
  - [quality/suspicious.html](file:///home/jp/PythonProject/cine_org/src/web/templates/quality/suspicious.html#L181-L182)
- **Échappement `html.escape(..., quote=True)`** dans les f-strings `HTMLResponse` : [share.py](file:///home/jp/PythonProject/cine_org/src/web/routes/share.py), [player.py](file:///home/jp/PythonProject/cine_org/src/web/routes/library/player.py), [edit_metadata.py](file:///home/jp/PythonProject/cine_org/src/web/routes/library/edit_metadata.py), [validation.py](file:///home/jp/PythonProject/cine_org/src/web/routes/validation.py), [reassociate.py](file:///home/jp/PythonProject/cine_org/src/web/routes/library/reassociate.py), [workflow.py](file:///home/jp/PythonProject/cine_org/src/web/routes/workflow.py) (et validation stricte de `entity_type`).
- **Isolation du test cassé** : [test_config_jellyfin_sharing.py](file:///home/jp/PythonProject/cine_org/tests/unit/test_config_jellyfin_sharing.py) (instancier `Settings(_env_file=None)` et `monkeypatch.delenv` pour que le test soit hermétique au `.env` local).

---

### Lot 2 — Persistance SQLite, Gestion des sessions & Bugs métier critiques

#### [MODIFY] [database.py](file:///home/jp/PythonProject/cine_org/src/infrastructure/persistence/database.py), [config.py](file:///home/jp/PythonProject/cine_org/src/config.py), [container.py](file:///home/jp/PythonProject/cine_org/src/container.py), [app.py](file:///home/jp/PythonProject/cine_org/src/web/app.py), [imdb_commands.py](file:///home/jp/PythonProject/cine_org/src/adapters/cli/commands/imdb_commands.py)
- **`_register_sqlite_udfs()` (`database.py:27-56`)** : ajouter sur chaque connexion :
  ```python
  cursor = dbapi_connection.cursor()
  cursor.execute("PRAGMA journal_mode=WAL")
  cursor.execute("PRAGMA busy_timeout=30000")
  cursor.execute("PRAGMA synchronous=NORMAL")
  cursor.execute("PRAGMA foreign_keys=ON")  # après contrôle PRAGMA foreign_key_check
  cursor.close()
  ```
- **Chemins ancrés sur `_PROJECT_ROOT`** (`config.py:49, 88`, `container.py:133`) :
  - `database_url` par défaut : `f"sqlite:///{_PROJECT_ROOT / 'cineorg.db'}"` (uniquement si non surchargé) ; `log_file` et `.cache/api` résolus par rapport à `_PROJECT_ROOT`.
  - Corriger `tmdb_enabled`/`tvdb_enabled`/`jellyfin_api_enabled` pour tester `bool(key and key.strip())`.
- **Gestion propre des sessions (`database.py`, `container.py`, appelants)** :
  - Ajouter `@contextmanager def session_scope() -> Iterator[Session]:` qui garantit `session.close()`.
  - Corriger les points chauds à fuite récurrente : `share/monitor.py`, `web/routes/share.py`, `web/routes/library/detail.py`, `transfer_step.py:124`, `batch_builder.py:237, 319`, `web/routes/quality.py` (ouvrir/fermer la session *à l'intérieur* du thread worker + `loop.call_soon_threadsafe`), `web/routes/maintenance.py` (ne plus cacher d'instances de service avec session ouverte dans `_analysis_cache`).
  - Corriger [imdb_commands.py#L221](file:///home/jp/PythonProject/cine_org/src/adapters/cli/commands/imdb_commands.py#L221) (`with session_scope() as session:`).
  - Dans [app.py#L48-L58](file:///home/jp/PythonProject/cine_org/src/web/app.py#L48-L58) (`lifespan`), fermer `tmdb_client`, `tvdb_client`, `jellyfin_client` et `api_cache`.
- **Migrations atomiques (`database.py:464-503`)** :
  - Déplacer `conn.commit()` *après* les backfills dans les migrations 14 et 15 ; déplacer `_extract_episode_end` de `adapters/cli/helpers.py` vers `src/utils/helpers.py`.

#### [MODIFY] Repositories (`series_repository.py`, `video_file_repository.py`, `episode_repository.py`, `movie_repository.py`) & [batch_builder.py](file:///home/jp/PythonProject/cine_org/src/adapters/cli/batch_builder.py)
- **`SQLModelSeriesRepository.save()`** : ne jamais écraser `original_title`, `director`, `cast_json`, `genres_json`, `overview`, `poster_path`, `tmdb_id`, `tvdb_id`, `imdb_id` avec `None`/vide si une valeur existe déjà (et respecter `preserve_overrides`) ; mettre à jour `tvdb_id` et `updated_at`.
- **`batch_builder.py:708-721`** : conserver explicitement `original_title`, `director`, `cast`, `overview`, `poster_path`, `genres` de `existing_series` quand absents.
- **`SQLModelVideoFileRepository.save()`** : assigner `existing.path = str(video_file.path)` lors des mises à jour (`UPDATE_PATH` dans `ImporterService`) et mettre à jour `updated_at`.
- **`SQLModelEpisodeRepository.save()`** : assigner `existing.is_extra = bool(episode.is_extra)` et `updated_at` ; ne pas injecter `series_id = 0` si `None` (lever `ValueError`).
- **`SQLModelMovieRepository.save()`** : assigner `existing.tmdb_id`, `existing.preserve_overrides` et `updated_at`.

#### [MODIFY] [auto_validator.py](file:///home/jp/PythonProject/cine_org/src/adapters/cli/auto_validator.py), [validation.py](file:///home/jp/PythonProject/cine_org/src/services/validation.py), [workflow_service.py](file:///home/jp/PythonProject/cine_org/src/services/workflow/workflow_service.py), [transfer_step.py](file:///home/jp/PythonProject/cine_org/src/services/workflow/transfer_step.py), [validate_commands.py](file:///home/jp/PythonProject/cine_org/src/adapters/cli/commands/validate_commands.py)
- **`auto_validator.py:387-446`** : conserver `score_validated` séparé de `duration_validated` et `episode_validated` afin que l'étape 4 ne valide **que** `score_validated` (sans écraser les candidats validés par durée/épisodes avec `candidates[0]`). Ne pas auto-valider en cas d'erreur API sur un candidat concurrent.
- **`validation.py:84-116`** : dans `should_auto_validate()`, trier une copie des candidats par `score` décroissant avant de comparer le 1er et le 2e score (et vérifier que `candidates[0]` est bien le top score si la liste a été triée par durée).
- **`workflow_service.py:107-138` & `transfer_step.py:37-48`** :
  - Ne pas appeler `_cleanup_orphans()` quand `config.dry_run=True`.
  - Passer `dry_run=config.dry_run` à `build_transfers_batch()` pour ne persister aucun `Movie`/`Series`/`Episode` en DB en simulation, et exécuter `_cleanup_dry_run()` dans un bloc `finally:`.
- **`validate_commands.py:98-209`** :
  - Supprimer la boucle `should_auto_validate` redondante dans `validate manual` (qui ré-auto-validait les `season_remaps` exclus).
  - Appeler la mise à jour `file_path`/`symlink_path` + recalcul de complétude après `execute_batch_transfer` dans `validate batch`.

#### [MODIFY] [jellyfin_sync_service.py](file:///home/jp/PythonProject/cine_org/src/services/jellyfin/jellyfin_sync_service.py) & [builder.py](file:///home/jp/PythonProject/cine_org/src/services/share/builder.py)
- **`_movie_sources()`** (dans les deux services) : toujours résoudre et préfixer la source principale `resolve_source(movie.symlink_path, movie.file_path)` (sauf si un `MoviePartModel` avec `part_number == 1` est déjà présent) avant d'ajouter les parties `>= 2` triées par `part_number`.

#### [MODIFY] [hash_service.py](file:///home/jp/PythonProject/cine_org/src/infrastructure/persistence/hash_service.py) & [transfer_executor.py](file:///home/jp/PythonProject/cine_org/src/services/migration/transfer_executor.py)
- **`compute_file_hash()` (ligne 57)** : pour `file_size <= 2 * sample_size`, lire et hacher la **totalité** du fichier (élimine l'angle mort 1–2 Mo).
- **Migration NAS (`transfer_executor.py`)** : ajouter `compute_full_file_hash()` (streaming XXH3-64 complet) pour vérifier l'intégrité des copies multi-Go ; copier vers un fichier `.part` temporaire plutôt que `--inplace` sur une cible existante, puis `os.replace()`.

#### [MODIFY] [series_merge.py](file:///home/jp/PythonProject/cine_org/src/services/series_merge.py), [delete.py](file:///home/jp/PythonProject/cine_org/src/web/routes/library/delete.py), [trash.py](file:///home/jp/PythonProject/cine_org/src/web/routes/library/trash.py)
- **`SeriesMergeService`** :
  - Contrôler le retour booléen de `create_symlink()` (lever une erreur et restaurer en cas d'échec).
  - Mettre à jour `VideoFileModel.symlink_path` et supprimer les `VideoFileModel` des perdants.
  - Intégrer `is_extra` et les chevauchements de plages `[episode_number, episode_end]` dans `_detect_conflicts()` ; départager les égalités en faveur de `"recipient"` (`new_score > existing_score`).
- **Corbeille (`delete.py` / `trash.py`)** :
  - Sérialiser `MoviePartModel` et `VideoFileModel` dans `TrashModel.metadata_json` et les restaurer dans `restore_item()`.
  - Dans `empty_trash()`, vérifier qu'aucun `MovieModel`/`MoviePartModel`/`EpisodeModel` actif ne référence encore `file_path` avant `delete()`, contrôler le retour booléen de `file_system.delete()`, et ne supprimer la ligne `TrashModel` que si la suppression physique a réussi (ou fichier déjà absent).

---

### Lot 3 — Précision métier, APIs externes, Maintenance & Hygiène

- **Parsing & Classement** :
  - [mediainfo_extractor.py](file:///home/jp/PythonProject/cine_org/src/adapters/parsing/mediainfo_extractor.py) : réordonner `AUDIO_CODEC_MAPPING` (clés les plus longues d'abord → débloque `E-AC3` et `DTS-HD`), table ISO 639-2 → 639-1 (filtre `und`), parsing robuste de `channel_s` et casts numériques protégés.
  - [guessit_parser.py](file:///home/jp/PythonProject/cine_org/src/adapters/parsing/guessit_parser.py) : helper `_first_or_value()` pour éviter les listes stringifiées (`"['Dolby TrueHD', 'Dolby Digital']"`).
  - [renamer.py](file:///home/jp/PythonProject/cine_org/src/services/renamer.py) & [batch_builder.py](file:///home/jp/PythonProject/cine_org/src/adapters/cli/batch_builder.py) : plafond final 255 octets UTF-8, support `part` dans `generate_series_filename()`, transmission de `fallback_subtitle_language` (`VOSTFR`) en batch normal.
  - [organizer.py](file:///home/jp/PythonProject/cine_org/src/services/organizer.py) & [constants.py](file:///home/jp/PythonProject/cine_org/src/utils/constants.py) : normalisation accents/casse dans `get_priority_genre()`, ajout `"familial" → "Films pour enfants"`, prise en compte `"Documentary"` en séries, Pass 3 mono-lettre, détection de cycles symlinks dans `_navigate_to_leaf()`.
  - [duplicate_detector.py](file:///home/jp/PythonProject/cine_org/src/services/duplicate_detector.py) & [quality_scorer.py](file:///home/jp/PythonProject/cine_org/src/services/quality_scorer.py) : détection des films fichiers plats dans `video/Films/`, inclusion `Documentaires/Series documentaires`, normalisation casse & `Resolution.label` (cinémascope).
- **APIs, Jellyfin, Concurrence & Maintenance** :
  - [tvdb_client.py](file:///home/jp/PythonProject/cine_org/src/adapters/api/tvdb_client.py), [tmdb_client.py](file:///home/jp/PythonProject/cine_org/src/adapters/api/tmdb_client.py), [retry.py](file:///home/jp/PythonProject/cine_org/src/adapters/api/retry.py) : `asyncio.Lock` + refresh JWT sur 401 + `is_closed` + `isinstance(str)` sur `nameTranslations` + pas de cache 7j sur `[]` ; protections `null` TMDB ; `Retry-After` robuste et honoré.
  - [nfo_builder.py](file:///home/jp/PythonProject/cine_org/src/services/jellyfin/nfo_builder.py) & [jellyfin_sync_service.py](file:///home/jp/PythonProject/cine_org/src/services/jellyfin/jellyfin_sync_service.py) : purge caractères de contrôle XML, garde-fou `--prune` (annule si erreurs ou montage vide), `episode_end` (`S01E01-E02`).
  - [completeness_checker.py](file:///home/jp/PythonProject/cine_org/src/services/completeness/completeness_checker.py) : `0` épisodes retournés → `"unverifiable"` (pas `"complete"`).
  - [share_service.py](file:///home/jp/PythonProject/cine_org/src/services/share/share_service.py), [funnel.py](file:///home/jp/PythonProject/cine_org/src/adapters/funnel.py), [credits_analyzer.py](file:///home/jp/PythonProject/cine_org/src/services/credits_analyzer.py), [transfer.py](file:///home/jp/PythonProject/cine_org/src/web/routes/transfer.py) : `asyncio.Lock` sur `ShareService`, `timeout=15` sur `tailscale`, `process.kill()` sur timeout `ffmpeg`, déport `asyncio.to_thread()` des I/O lourdes, timeout/annulation sur `conflict_event.wait()`, `json.dumps` dans `workflow.py`.
  - [executors.py](file:///home/jp/PythonProject/cine_org/src/services/cleanup/executors.py), [report_cache.py](file:///home/jp/PythonProject/cine_org/src/services/cleanup/report_cache.py), [repair_service.py](file:///home/jp/PythonProject/cine_org/src/services/repair/repair_service.py), [canonical_renamer.py](file:///home/jp/PythonProject/cine_org/src/services/canonical_renamer.py), [relink_service.py](file:///home/jp/PythonProject/cine_org/src/services/relink_service.py), [movie_parts.py](file:///home/jp/PythonProject/cine_org/src/services/movie_parts.py), [file_system.py](file:///home/jp/PythonProject/cine_org/src/adapters/file_system.py) : propagation DB multi-tables, sérialisation + invalidation `cross_genre_duplicates`, `glob.escape()`, rollbacks DB/FS, échappement `LIKE`, `EXDEV` dans `atomic_move`, `l’` dans `strip_article`, logs Loguru `{}` et passe `ruff`.

---

## Verification Plan

### Automated Tests (TDD : écrire chaque test de non-régression avant le correctif)
Pour chaque lot, ajout de tests unitaires ciblés reproduisant exactement les failles/bugs avant correction :
- **Lot 1** :
  - `tests/unit/test_sandbox_service.py` & `tests/unit/services/test_sandbox_audit.py` : audit qui lève une exception / `auditor=None` → suppression refusée ; Partie 2 en sandbox face à Partie 1 en bibliothèque → `MISSING` (jamais `REPLACED`) ; soumission du dossier sandbox racine → refusée ; collision `sandbox_orphans` → suffixée.
  - `tests/unit/test_hardlink_service.py` & `tests/unit/test_deluge_client.py` : `_unlink_entry` avec `st_nlink == 1` → bloqué ; résidu `.part` préservé, `.nfo` supprimé ; `rpc.disconnect()` appelé dans `finally` même sur erreur.
  - `tests/unit/services/test_transferer.py` & `tests/unit/web/test_transfer_*.py` : échec `create_symlink` → fichier remis à `source`, absent de `storage`, aucun `HardlinkModel` créé ; `keep_new` utilise `storage_dir/.trash`.
  - `tests/unit/test_series_renamer.py` : dossier parent non-`Saison` → dossier `parent.parent` jamais renommé ; `already_canonical` met à jour `symlink_path` si dossier `video/` déplacé.
  - `tests/unit/test_player.py`, `tests/unit/test_config_routes.py`, `tests/unit/test_config_jellyfin_sharing.py` : `shlex.quote` sur nom avec `$(id)` et `"`, rejet `ssh_host` commençant par `-`, rejet `\n` dans `.env`, `GET /config` ne contient pas la clé brute, `test_jellyfin_sharing_defaults` passe même avec `.env` présent.
- **Lot 2** :
  - Tests SQLite PRAGMAs (`WAL`, `busy_timeout`), `imdb stats` sans `TypeError`, `SeriesRepository.save()` préservant `original_title`/`director`/`cast`, `VideoFileRepository.save()` mettant à jour `path`, `EpisodeRepository.save()` mettant à jour `is_extra`.
  - Tests `auto_validator` (candidat #2 validé par durée/épisode conservé après étape 4), `should_auto_validate` sur liste triée par durée, `workflow --dry-run` ne touchant ni `PendingValidation` existants ni `Movie`/`Series`/`Episode`.
  - Tests `JellyfinSyncService` & `ShareBuilder` sur film 2 parties (Partie 1 + Partie 2 liées en `cd1`/`cd2`), `compute_file_hash` sur fichier 1,5 Mo modifié à l'octet 1,2 Mo, `SeriesMergeService` (échec `create_symlink`, sync `VideoFileModel`, égalité → `recipient`), corbeille multi-parties + protection `empty_trash`.
- **Lot 3** :
  - Tests `MediaInfoExtractor` (`E-AC-3`, `DTS-HD MA`, `ger`/`jpn`/`und`, `channel_s="6"`), `RenamerService` (noms > 255 octets UTF-8, `part` séries), `OrganizerService` (`Comédie`, `Familial`, `Documentary`, cycle symlink), `DuplicateDetector` (films plats), `TVDBClient` (401 refresh, `nameTranslations="eng,jpn"`), `nfo_builder` (caractères de contrôle XML), `CompletenessChecker` (0 épisodes).

Commandes exécutées à la fin de chaque lot :
```bash
uv run --extra dev ruff check src tests
uv run --extra dev pytest -q
```

### Manual Verification
1. Ouvrir `GET /config` dans le navigateur : vérifier que les champs API TMDB/TVDB affichent la valeur masquée (`••••`) et qu'une sauvegarde sans toucher aux clés les préserve intactes dans `.env`.
2. Cliquer sur les actions sur un film comportant une apostrophe dans le titre (ex. *L'Enfant*) dans Validation / Transfert / Doublons : vérifier l'absence d'erreur JS console.
3. Lancer `uv run python -m src.main imdb stats` et `uv run python -m src.main process --dry-run` : vérifier l'absence de crash et l'intégrité de la file en attente Web.
4. Contrôler en lecture seule `sqlite3 cineorg.db "PRAGMA foreign_key_check; PRAGMA journal_mode;"`.
