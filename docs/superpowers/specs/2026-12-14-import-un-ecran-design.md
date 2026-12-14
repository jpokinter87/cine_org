# Import en un écran — design

Date : 2026-12-14 · Branche : `feat/import-un-ecran` (worktree `../cine_org-import-un-ecran`)

## Contexte

Deux incidents du 2026-12-14 :

1. **Fausses fiches (Blade Runner 2099, Undercover).** `build_transfers_batch`
   (`src/adapters/cli/batch_builder.py`) enregistre séries, épisodes et films en base **dès la
   préparation** du transfert (l. 790, 801, 878). Si le transfert n'est jamais lancé, ou si un
   élément est renvoyé en validation, la bibliothèque contient des fiches sans fichier.
   `_discard_prepared_records` (`src/web/routes/transfer.py`) n'est qu'un pansement pour le
   renvoi en validation ; un batch abandonné laisse ses fiches.
2. **Saison perdue (The Killing S3).** Le scan a vu des fichiers **en cours de
   téléchargement** (préallocation Deluge : taille finale, 95-98 % de blocs nuls, `nlink = 1`).
   Ils ont été transférés et suivis en base à la place des copies complètes.

Par ailleurs, le parcours web passe par trois écrans (Workflow → Validation → Transfert) pour
une seule intention : faire entrer les nouveaux téléchargements dans la bibliothèque.

## Objectif

Faire entrer un téléchargement dans la bibliothèque en une passe fiable : aucun fichier
inachevé n'est proposé, aucune fiche n'existe avant que son fichier soit réellement rangé, et
le parcours tient à terme dans un seul écran.

## Découpage (validé)

Trois PR successives, chacune livrable seule :

1. **Garde-fou** des téléchargements inachevés au scan.
2. **Étape A** : la préparation n'écrit plus en base ; les fiches naissent après le
   déplacement réussi. Aucun changement visible.
3. **Étape B** : un écran unique remplace Validation + Transfert. Spécifié en détail (avec
   maquettes) une fois A livrée ; seules les intentions figurent ci-dessous.

## 1. Garde-fou — décisions (validées)

1. **Deluge fait foi.** Un fichier vidéo appartenant à un torrent dont la progression **de ce
   fichier** est < 100 % est écarté du scan. Une seule requête RPC par scan
   (`core.get_torrents_status` avec `files`, `save_path`, `file_progress`).
2. **Repli : sondage du contenu**, quand Deluge est injoignable / non configuré, ou quand le
   fichier n'appartient à aucun torrent (copie manuelle). Lecture de 64 positions
   réparties × 64 Kio (200 mesurées à 4-17 s par fichier sur le NAS, 64 à ~2 s, sans faux
   positif sur 16 fichiers réels) ; le fichier est écarté si **plus de 5 %** des blocs lus sont entièrement
   nuls, ou si un `.mkv` ne commence pas par l'en-tête EBML `1a45dfa3`.
3. **Pas d'écart silencieux.** Les fichiers écartés sont listés dans les résultats du workflow
   (web et CLI) : « En cours de téléchargement (N) », avec le motif (« Deluge : 63 % »,
   « 41 % de blocs vides », « en-tête MKV absent »). Ils ne sont pas marqués : le scan suivant
   les reprend dès qu'ils sont complets.
4. **Périmètre.** Seuls les fichiers déjà retenus par le scan (vidéo, `nlink == 1`, non
   ignorés) sont contrôlés : le coût (~4 Mo lus, ~2 s par fichier) reste borné aux nouveautés.
   S'applique à `scan_downloads` et à `scan_undersized_files`.
5. Comparaison de chemins Deluge / CineOrg sur chemins normalisés (`os.path.normpath`), testée
   avec « Séries ».

## 2. Étape A — décisions

1. **Préparation sans écriture.** `build_transfers_batch` ne fait plus que des lectures
   (série existante par `tvdb_id` pour réutiliser ses notes, détection de doublons). Le batch
   transporte les **entités** construites (`movie` ou `series` + `episode`) au lieu de
   `movie_id` / `series_id` / `episode_id`. Le paramètre `dry_run` disparaît (c'est désormais le
   seul comportement).
2. **Une seule fonction d'enregistrement après transfert**, partagée par le web
   (`_run_web_transfer`), le workflow CLI (`TransferStepMixin`) et `validate` CLI. Pour chaque
   transfert réussi : upsert de la fiche (les dépôts retrouvent déjà un film par `tmdb_id`, une
   série par `tvdb_id` puis `tmdb_id`, un épisode par série + saison + numéro) avec `file_path`
   **et** `symlink_path`, ou `MoviePart` pour une partie non primaire. Remplace les deux copies
   de `_update_db_paths` (web et `transfer_step.py`).
3. **Échec d'enregistrement après déplacement réussi (validé) : on n'annule pas le
   déplacement.** Le fichier reste rangé ; le compte rendu le signale « transféré, fiche non
   créée » avec son chemin, l'erreur est journalisée ; récupération via `import`/`enrich`.
4. **Suppression du pansement** `_discard_prepared_records` : renvoyer un élément en
   validation le retire simplement du batch.
5. **Complétude des séries** recalculée sur les séries effectivement enregistrées (identifiants
   connus après l'upsert), comme aujourd'hui.
6. Invariants d'ingestion conservés : enrichissement des notes inchangé (toujours fait à la
   préparation, en mémoire), un seul chemin pour tous les points d'entrée.

## 3. Étape B — intentions (à détailler après A)

- Un écran « Import » : scan → liste des fichiers avec leur proposition (auto-validés, à
  arbitrer, en cours de téléchargement) → arbitrage en place → transfert → compte rendu.
- Les doublons et conflits restent arbitrés avant le déplacement (logique existante réutilisée).
- Les anciennes pages Validation et Transfert sont retirées une fois l'écran en place.
- Questions ouvertes : disposition, traitement par lot vs fichier par fichier, place de la
  recherche manuelle de candidat. Maquettes à valider avant le plan de B.

## Critères de succès

- Garde-fou : un fichier préalloué inachevé (Deluge < 100 % ou > 5 % de blocs nuls) n'apparaît
  jamais dans les propositions ; il est listé avec son motif ; il est repris une fois complet.
- A : après une préparation abandonnée, la base est identique à avant (test) ; après un
  transfert, chaque fichier rangé a sa fiche avec `file_path` et `symlink_path` ; une partie de
  film multi-parties rejoint la fiche existante.
- Suite de tests verte, ruff propre sur les fichiers modifiés, README à jour.
