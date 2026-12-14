# Import en un écran — étape B (écran unique) — design

Date : 2026-12-14 · Branche : `feat/import-ecran-unique` (worktree `../cine_org-import-un-ecran`)
Complète `2026-12-14-import-un-ecran-design.md` (§ 3). Garde-fou (PR #41) et étape A (PR #42)
sont livrés.

## Maquette validée

Canevas privé : https://claude.ai/artifact/FSfrWPTv8CD9MT6Vtrf7e5 — **variante D** (cadres
« D · Hybride — vue d'ensemble » et « D · Hybride — arbitrage d'un fichier »). Les variantes
A, B et C ont été écartées.

### Décisions de l'utilisateur (2026-12-14)

1. **Disposition D** : colonne de gauche permanente + zone de droite qui affiche soit la vue
   d'ensemble, soit l'arbitrage d'un fichier.
2. Colonne de gauche reprise de B : **filtres en pastilles** (Tout · À arbitrer · Doublon ·
   Prêts) et **puces de couleur** dont la forme porte aussi le statut (rond plein ambre = à
   arbitrer, carré rose = doublon, rond vide vert = prêt). Les **intertitres** par statut sont
   conservés.
3. **Ranger les prêts sans attendre** : le bouton « Ranger les N prêts » transfère tout ce qui
   est prêt ; les fichiers à arbitrer et les doublons non tranchés restent en attente pour un
   passage suivant.

## L'écran

Route `/import`, entrée « Import » de la navigation, qui remplace « Traitement »,
« Validation » et « Transfert ».

- **Colonne de gauche** : titre, bouton « Rescanner », heure et volume du dernier scan,
  filtres, entrée « Vue d'ensemble », puis les fichiers groupés par statut (à arbitrer,
  doublon, prêts ; un épisode de série est regroupé par série et saison), puis l'encart « En
  cours de téléchargement » (nom — motif, issu du garde-fou). Sur téléphone la colonne passe
  au-dessus.
- **Vue d'ensemble** (zone de droite par défaut) : bandeau « N fichiers attendent ton choix →
  Arbitrer » s'il y en a ; les doublons avec le bouton recommandé (★) et « Comparer… » qui
  ouvre le dialogue de comparaison existant ; les prêts avec leur dossier de destination, leur
  score et un bouton « Changer » ; les « cas particuliers » TVDB (groupes d'épisodes hors
  canon) s'il y en a, avec leurs trois actions actuelles.
- **Arbitrage d'un fichier** (clic sur un fichier à arbitrer, ou « Arbitrer ») : nom, type,
  taille et durée ; « Visionner » et « Ignorer » ; recherche (titre ou id TMDB / TVDB / IMDb) ;
  cartes candidats (affiche, score, source, genres, distribution, synopsis) avec « Choisir »
  et raccourcis 1, 2… Après un choix, passage au fichier suivant à arbitrer, puis retour à la
  vue d'ensemble quand il n'en reste plus.
- **Barre du bas** permanente : « N prêts seront rangés · X à arbitrer et Y doublons restent
  en attente » + « Ranger les N prêts » (désactivé à 0).
- **Rangement** : la zone de droite affiche la progression (SSE existant) et les conflits à
  trancher en cours de route (dialogue existant), puis le **compte rendu** : rangés avec
  fiche, « rangé, fiche non créée » (avec chemin et conseil `import`/`enrich`), ignorés, en
  cours de téléchargement ; boutons « Voir dans la bibliothèque » et « Nouveau scan ».

## Fonctionnement

### Statuts affichés et source de vérité

| Statut affiché | Source |
|---|---|
| À arbitrer | `PendingValidation` en `PENDING` |
| Prêt | `VALIDATED`, présent dans le lot préparé, sans doublon non tranché |
| Doublon | `VALIDATED`, lot préparé, `has_duplicate` sans `duplicate_resolution` |
| En préparation | `VALIDATED` pas encore dans le lot préparé (état transitoire) |
| En cours de téléchargement | `WorkflowProgress.incomplete_files` du dernier scan (mémoire) |

La base reste la source de vérité des choix ; le lot préparé (`app.state.transfer_batch`)
reste un cache en mémoire, perdu au redémarrage et reconstruit à la demande.

### Préparation du lot

`build_transfers_batch` compare les fichiers entre eux (parties d'un film, collisions de nom
de destination, doublons de série) : on ne prépare pas fichier par fichier. **Le lot est
reconstruit en entier** sur tous les `VALIDATED` dès qu'il est périmé : à l'ouverture de
l'écran s'il est absent, après un scan, après un choix ou un « Changer ». La reconstruction
tourne en arrière-plan (progression `BatchPrepareProgress` existante) ; les appels API sont
servis par le cache disque (`adapters/api/cache.py`), ce qui doit la rendre courte — à
**mesurer en étape 1** ; si elle dépasse ~5 s pour 20 fichiers, on revoit la stratégie avant
d'aller plus loin.

Les résolutions de doublons déjà prises sont reportées sur le lot reconstruit (clé : titre +
année, comme `resolve-duplicate`).

### Actions

| Action | Effet | Réutilise |
|---|---|---|
| Rescanner | lance le workflow (scan + matching + auto-validation), puis reconstruit le lot | `_run_web_workflow`, SSE `/workflow/progress` |
| Choisir | valide le candidat (+ cascade série / titre), lot périmé | `validate_candidate`, `_auto_validate_series_episodes` |
| Ignorer | rejette le fichier | `reject_pending` |
| Visionner | lance le lecteur | `/validation/{id}/play` |
| Chercher | recherche manuelle / par id | `search_manual`, `search_by_external_id` |
| Changer (prêt) | remet en arbitrage (+ cascade inverse série), retire du lot | logique de `send-back` |
| Trancher un doublon | pose la résolution sur le lot | `resolve-duplicate` |
| Ranger les N prêts | transfère **seulement** les prêts ; les autres restent | `_run_web_transfer`, SSE `/transfer/progress`, `resolve-conflict` |

Après le rangement, les éléments rangés quittent la file (`_clear_settled_pendings`, déjà en
place) ; le lot est reconstruit pour ce qui reste.

### Ce qui disparaît

- Pages `/workflow`, `/validation`, `/validation/{id}` et `/transfer` : remplacées par des
  redirections vers `/import` (les favoris continuent de marcher). Leurs templates de page
  sont supprimés ; les fragments et endpoints réutilisés sont déplacés ou conservés.
- Le bouton « Simuler le transfert » (dry-run web) n'est pas repris : l'étape A a rendu la
  préparation sans écriture, la vue d'ensemble montre déjà chaque destination. Le dry-run CLI
  reste.
- Liens de l'accueil et de la navigation pointés vers `/import`.

La CLI (`process`, `validate`, `pending`) n'est pas touchée.

## Hors périmètre

- Changement des règles de scoring, d'auto-validation ou de détection de doublons.
- Persistance du lot préparé entre deux redémarrages.
- Contrôle de la bibliothèque existante pour les fichiers incomplets (chantier suivant).

## Critères de succès

- Un scan, des arbitrages et un rangement se font sans quitter `/import`.
- « Ranger les N prêts » ne déplace que les prêts ; après coup, les fichiers à arbitrer et
  les doublons non tranchés sont toujours là, avec leurs choix.
- Un « Changer » ou un « Choisir » se reflète dans la vue d'ensemble (statut, destination)
  sans rechargement manuel.
- Les anciennes URL redirigent vers `/import` ; aucun lien mort dans la navigation.
- Tests verts (routes `/import` : statuts, rangement partiel, redirections), ruff propre sur
  les fichiers modifiés, README à jour (section Import remplaçant Traitement / Validation /
  Transfert).
