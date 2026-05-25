# CineOrg

Application de gestion de vidéothèque personnelle. Scanne les téléchargements, identifie les contenus via TMDB/TVDB, renomme et organise les fichiers selon un format standardisé, et crée des symlinks pour le mediacenter.

> 📖 **Documentation détaillée** dans [`docs/`](docs/) :
> - [docs/architecture.md](docs/architecture.md) — Architecture hexagonale, DI, persistance, pipeline
> - [docs/association.md](docs/association.md) — Pipeline d'association et de réassociation TMDB/TVDB
> - [docs/hardlinks.md](docs/hardlinks.md) — Seeding via hardlinks et purge

## Table des matières

- [Installation](#installation)
  - [Setup développement](#setup-développement)
- [Configuration](#configuration)
- [Architecture](#architecture)
  - [Modèle de stockage dual](#modèle-de-stockage-dual)
  - [Organisation des films](#organisation-des-films)
  - [Organisation des séries](#organisation-des-séries)
  - [Subdivision alphabétique](#subdivision-alphabétique)
- [Workflow de traitement](#workflow-de-traitement)
  - [Zone de staging](#zone-de-staging)
  - [Validation automatique et manuelle](#validation-automatique-et-manuelle)
  - [Détection des doublons](#détection-des-doublons)
  - [Hardlinks et seeding](#hardlinks-et-seeding)
  - [Sandbox](#sandbox)
- [Peupler la base de données séries](#peupler-la-base-de-données-séries)
- [Notes et évaluations](#notes-et-évaluations)
  - [Notes TMDB](#notes-tmdb)
  - [Notes IMDb](#notes-imdb)
- [Commandes](#commandes)
  - [Enrichissement](#enrichissement)
  - [Nettoyage et réorganisation](#nettoyage-et-réorganisation)
  - [Regroupement par préfixe de titre](#regroupement-par-préfixe-de-titre)
  - [Réparation des symlinks cassés](#réparation-des-symlinks-cassés)
  - [Consolidation des fichiers externes](#consolidation-des-fichiers-externes)
  - [Migration depuis anciens NAS](#migration-depuis-anciens-nas)
    - [Mode raw (`--include-raw`)](#mode-raw---include-raw)
    - [migrate-nas review — Review interactive des items en attente](#migrate-nas-review--review-interactive-des-items-en-attente)
    - [migrate-nas apply (étendu)](#migrate-nas-apply-étendu)
    - [Page web `/migration/review`](#page-web-migrationreview)
  - [Purge des hardlinks](#purge-des-hardlinks)
- [Format de nommage](#format-de-nommage)
- [Interface web](#interface-web)
  - [Lancement du serveur](#lancement-du-serveur)
  - [Tableau de bord](#tableau-de-bord)
  - [Bibliothèque](#bibliothèque)
  - [Filtres et recherche](#filtres-et-recherche)
  - [Courts-métrages dans la bibliothèque](#courts-métrages-dans-la-bibliothèque)
  - [Fiches détaillées](#fiches-détaillées)
  - [Correction des associations TMDB](#correction-des-associations-tmdb)
  - [Lecteur vidéo intégré](#lecteur-vidéo-intégré)
  - [Traitement et validation](#traitement-et-validation)
  - [Transfert](#transfert)
  - [Qualité et doublons](#qualité-et-doublons)
  - [Corbeille](#corbeille)
  - [Maintenance](#maintenance)
  - [Configuration](#configuration-web)
- [Stack technique](#stack-technique)

## Installation

```bash
# Cloner le projet
git clone <repo-url>
cd cine_org

# Installer avec uv
uv sync

# Vérifier l'installation
uv run cineorg --help
```

### Setup développement

Pour contribuer au projet, installer les deps de dev et activer le hook
pre-commit (ruff lint sur les fichiers staged à chaque `git commit`) :

```bash
# Installe pytest, ruff, pre-commit, etc.
uv sync --extra dev

# Active le hook git localement (une seule fois par clone)
uv run pre-commit install

# (Optionnel) Vérifier le lint sur tout le repo
uv run pre-commit run --all-files
```

Le hook rejette les commits qui introduisent des erreurs ruff. Pour
bypasser ponctuellement : `git commit --no-verify`.

## Configuration

### Variables d'environnement

CineOrg se configure via des variables d'environnement préfixées par `CINEORG_`. Vous pouvez les définir dans un fichier `.env` à la racine du projet.

```bash
# Créer le fichier .env
cat > .env << 'EOF'
# === RÉPERTOIRES ===
# Répertoire des téléchargements (avec sous-dossiers Films/ et Series/)
CINEORG_DOWNLOADS_DIR=~/telechargements

# Répertoire de stockage physique des fichiers
CINEORG_STORAGE_DIR=~/Videos/stockage

# Répertoire des symlinks pour le mediacenter
CINEORG_VIDEO_DIR=~/Videos/video

# === BASE DE DONNÉES ===
CINEORG_DATABASE_URL=sqlite:///cineorg.db

# === CLÉS API (optionnelles mais recommandées) ===
# TMDB : https://www.themoviedb.org/settings/api
CINEORG_TMDB_API_KEY=votre_cle_tmdb

# TVDB : https://thetvdb.com/api-information
CINEORG_TVDB_API_KEY=votre_cle_tvdb

# === TRAITEMENT ===
# Taille minimum des fichiers en MB (ignore les petits fichiers)
CINEORG_MIN_FILE_SIZE_MB=100

# Seuil de score pour validation automatique (0-100)
CINEORG_MATCH_SCORE_THRESHOLD=85

# Nombre max de fichiers par sous-répertoire avant subdivision
CINEORG_MAX_FILES_PER_SUBDIR=50

# === LOGGING ===
CINEORG_LOG_LEVEL=INFO
CINEORG_LOG_FILE=logs/cineorg.log
EOF
```

### Paramètres disponibles

| Variable | Défaut | Description |
|----------|--------|-------------|
| `CINEORG_DOWNLOADS_DIR` | `~/Downloads` | Répertoire de téléchargements à scanner |
| `CINEORG_STORAGE_DIR` | `~/Videos/storage` | Stockage physique des fichiers organisés |
| `CINEORG_VIDEO_DIR` | `~/Videos/video` | Symlinks pour le mediacenter |
| `CINEORG_DATABASE_URL` | `sqlite:///cineorg.db` | URL de la base de données |
| `CINEORG_TMDB_API_KEY` | (vide) | Clé API TMDB pour les films |
| `CINEORG_TVDB_API_KEY` | (vide) | Clé API TVDB pour les séries |
| `CINEORG_MIN_FILE_SIZE_MB` | `100` | Taille minimum en MB |
| `CINEORG_MATCH_SCORE_THRESHOLD` | `85` | Seuil de validation auto (%) |
| `CINEORG_MAX_FILES_PER_SUBDIR` | `50` | Max fichiers par sous-dossier |
| `CINEORG_HARDLINK_RETENTION_DAYS` | `30` | TTL des hardlinks de seeding (jours) |
| `CINEORG_SANDBOX_DIR` | `{storage}/.sandbox` | Sandbox orphelins (même volume que storage) |
| `CINEORG_LOG_LEVEL` | `INFO` | Niveau de log (DEBUG, INFO, WARNING, ERROR) |

## Architecture

### Modèle de stockage dual

CineOrg utilise un modèle de **stockage dual** séparant les fichiers physiques des symlinks :

```
~/Videos/
├── storage/          # Fichiers physiques (ne bougent jamais)
│   ├── Films/
│   │   └── Genre/Subdivision/fichier.mkv
│   └── Séries/
│       └── Type/Subdivision/Titre (Année)/Saison XX/fichier.mkv
│
└── video/            # Symlinks (réorganisés librement)
    ├── Films/        # Miroir de storage/Films/
    └── Séries/       # Miroir de storage/Séries/
```

**Principe clé :** Le répertoire `video/` (symlinks) **dicte la structure visible** par le mediacenter. Lors des réorganisations (subdivision de répertoires trop peuplés), seuls les symlinks sont déplacés — les fichiers physiques restent en place dans `storage/`.

**Avantages :**
- Performances : pas de déplacement de gros fichiers lors des réorganisations
- Sécurité : les fichiers originaux ne sont jamais touchés après le premier transfert
- Flexibilité : structure du mediacenter modifiable sans impact sur le stockage

### Organisation des films

#### Structure : Films/Genre/[Subdivision]/

```
video/Films/
├── Animation/
│   ├── A-F/
│   │   ├── Akira (1988) FR DTS HEVC 1080p.mkv → ../../storage/...
│   │   └── ...
│   └── G-Z/
├── Science-Fiction/
│   ├── A-I/
│   │   ├── Avatar (2009) FR DTS-HD MA HEVC 2160p.mkv
│   │   └── Inception (2010) FR DTS H264 1080p.mkv
│   └── J-Z/
│       └── Matrix (1999) EN DTS H264 1080p.mkv
├── Action & Aventure/
│   └── ...
└── Drame/
    └── ...
```

#### Hiérarchie des genres

Quand un film appartient à plusieurs genres, le **premier genre correspondant dans la hiérarchie** est sélectionné :

1. Animation
2. Science-Fiction
3. Fantastique
4. Horreur
5. Action
6. Aventure
7. Comédie
8. Drame
9. Thriller
10. Crime
11. Guerre
12. Western
13. Romance
14. Musical
15. Documentaire
16. Famille
17. Histoire
18. Mystère
19. Téléfilm

Exemple : Un film "Action/Science-Fiction" sera classé dans **Science-Fiction** (priorité 2 > priorité 5).

#### Mapping des genres API

Les genres TMDB sont mappés vers des noms de dossiers français :

| Genre API | Dossier |
|-----------|---------|
| `action`, `aventure` | Action & Aventure |
| `science-fiction` | SF |
| `crime` | Policier |
| `animation` | Animation |

### Organisation des séries

#### Structure : Séries/{Type}/[Subdivision]/Titre (Année)/Saison XX/

```
video/Séries/
├── Séries TV/                    # Séries classiques
│   ├── A-M/
│   │   ├── Breaking Bad (2008)/
│   │   │   ├── Saison 01/
│   │   │   │   ├── Breaking Bad (2008) - S01E01 - Pilot - EN AAC H264 720p.mkv
│   │   │   │   └── ...
│   │   │   └── Saison 02/
│   │   └── Game of Thrones (2011)/
│   │       └── ...
│   └── N-Z/
│       └── ...
│
├── Animation/                    # Animation occidentale (Cartoon Network, etc.)
│   ├── A-F/
│   │   └── Avatar, le dernier maître de l'air (2005)/
│   └── ...
│
└── Mangas/                       # Anime japonais
    ├── A-H/
    │   ├── Attack on Titan (2013)/
    │   └── Death Note (2006)/
    └── I-Z/
        └── Naruto (2002)/
```

#### Classification par type

La classification se base sur les genres retournés par l'API TVDB :

| Genre TVDB | Type |
|------------|------|
| `anime` | **Mangas** (animation japonaise) |
| `animation` (sans `anime`) | **Animation** (occidentale) |
| Autres | **Séries TV** |

### Subdivision alphabétique

#### Tri alphabétique multilingue

Les articles sont **retirés du début des titres** pour le tri :

| Langue | Articles ignorés |
|--------|------------------|
| Français | le, la, les, l', un, une, des, de, du, au, aux |
| Anglais | the, a, an |
| Allemand | der, die, das, ein, eine |
| Espagnol | el, los, las |

Exemples :
- "The Matrix" → classé sous **M** (pas T)
- "L'Odyssée" → classé sous **O** (pas L)
- "Les Misérables" → classé sous **M**
- "De parfaites demoiselles" → classé sous **P** (pas D)
- "Du plomb dans la tête" → classé sous **P** (pas D)
- "Au service de la France" → classé sous **S** (pas A)

#### Création des subdivisions

Quand un répertoire dépasse `max_files_per_subdir` (50 par défaut), il est subdivisé :

| Contenu | Subdivision |
|---------|-------------|
| Peu de fichiers | Lettres simples : `A`, `B`, `C` |
| Plus de fichiers | Plages : `A-F`, `G-M`, `N-Z` |
| Beaucoup de fichiers | Préfixes : `Ba-Bi`, `Me-My`, `Sh-Sy` |

L'algorithme de subdivision :
- **Équilibre les groupes** : répartition homogène (pas de groupe résiduel de 9 items)
- **Couvre la plage parente** : un sous-répertoire `S-Z` produit des plages `Sa-Te` / `Ti-Zz`
- **Exclut les items hors plage** : un film mal classé (ex: Jadotville dans S-Z) est signalé séparément
- **Pas de chevauchement** : les coupures se font aux frontières de clés alphabétiques
- **Normalise les accents** : "Éternel" est trié entre D et F (pas après Z)
- **Format cohérent** : toujours `Start-End` (jamais une borne unique)

Caractère spécial `#` : pour les titres commençant par des chiffres ou symboles.

#### Sous-répertoires de préfixe de titre

En complément des plages alphabétiques, CineOrg reconnaît les **sous-répertoires de regroupement par préfixe de titre**. Quand plusieurs films partagent le même premier mot (après suppression de l'article), ils peuvent être regroupés dans un sous-répertoire portant ce préfixe.

```
video/Films/Drame/A-Ami/
├── American/                      # Préfixe de titre
│   ├── American Beauty (1999) MULTi HEVC 1080p.mkv
│   ├── American History X (1998) MULTi HEVC 1080p.mkv
│   └── American Son (2019) MULTi x264 1080p.mkv
├── Amant/                         # Regroupe L'Amant, Les Amants, etc.
│   ├── L'Amant (1992) FR HEVC 1080p.mkv
│   └── Les Amants (1958) FR HEVC 1080p.mkv
└── Amadeus (1984) MULTi HEVC 1080p.mkv
```

La navigation récursive reconnaît automatiquement ces répertoires : un nouveau film "American Gangster" sera correctement dirigé vers `A-Ami/American/`.

La commande `regroup` (voir ci-dessous) permet de détecter les préfixes récurrents et de créer ces regroupements automatiquement.

## Workflow de traitement

### Flux de données

```
Téléchargements/
    Films/ ou Series/
         └── [fichiers vidéo]
              ↓
         Scanner (taille, extensions, patterns ignorés, st_nlink > 1)
              ↓
         Parser (guessit + mediainfo)
         (titre, année, épisode, codecs, langues, durée)
              ↓
         Matcher (recherche TMDB/TVDB, cache série, scoring)
              ↓
         Validation
              ├─ Score ≥ 85% ET candidat unique → AUTO-VALIDATION
              └─ Sinon → STAGING (validation manuelle requise)
              ↓
         Détection doublons pré-transfert (résolution dialog)
              ↓
         Transfert atomique
              ├─ Déplacement → storage/
              ├─ Création symlink → video/
              └─ Hardlink seeding downloads/ ↔ storage/ (non bloquant cross-device)
              ↓
         Enrichissement (collections, notes, IMDb IDs, credits…)
              ↓
         Bibliothèque organisée
```

> 📖 Détail complet du pipeline : [docs/association.md](docs/association.md).

### Zone de staging

La zone de staging est un **espace temporaire** pour les fichiers nécessitant une validation utilisateur.

#### Quand un fichier va en staging

- Score de correspondance < 85 %.
- Plusieurs candidats au-dessus du seuil (ambiguïté à trancher manuellement).
- Aucun candidat trouvé.

#### Commandes staging

```bash
# Voir les fichiers en attente
uv run cineorg pending

# Valider manuellement
uv run cineorg validate manual
```

### Validation automatique et manuelle

#### Seuils d'auto-validation

| Condition | Action |
|-----------|--------|
| Score ≥ 85 % **ET** candidat unique | Auto-validation |
| Plusieurs candidats au-dessus du seuil | Validation manuelle (ambiguïté) |
| Aucun candidat / score < 85 % | Validation manuelle |

#### Formule de scoring

**Films :**
```
Avec durée disponible :
  Score = 50% × titre + 25% × année + 25% × durée

Sans durée (fallback) :
  Score = 67% × titre + 33% × année

Où :
- titre : token_sort_ratio avec normalisation accents/ligatures, bilingue (localisé ET original)
- année : 1.0 si exact, 0.5 si ±1 an, 0 au-delà
- durée : 1.0 si ±10%, 0.5 si ±20%, 0 au-delà
```

**Séries :**
```
Score = 100% × titre (avec filtrage par nombre d'épisodes compatible)
```

#### Matching bilingue

Pour les films, le système compare le titre recherché avec **le titre localisé ET le titre original**, gardant le meilleur score. Cela gère les cas comme :
- Recherche "Kill Bill" → Candidat "Kill Bill Vol. 1" (japonais : "キル・ビル")

### Détection des doublons

La détection des doublons est effectuée **avant** le transfert. Un dialogue overlay dans le résumé batch propose une décision pour chaque conflit, avec cascade par série.

**Critères de détection** :

- Titre normalisé (articles Le/La/The/A ignorés, accents retirés, ponctuation).
- Année exacte.
- Pour les séries : saison + épisode déjà présents en DB (les saisons partielles sont respectées).

**Cascade série** : si plusieurs épisodes d'une même série (titre + année) sont en doublon, la décision prise sur un épisode s'applique automatiquement à tout le groupe.

**Scoring qualité** (pour aider la décision keep-new / keep-old) :

| Critère | Poids |
|---------|------:|
| Résolution | 25 % |
| Codec vidéo | 20 % |
| Bitrate vidéo (normalisé par codec) | 25 % |
| Codec audio | 15 % |
| Bitrate audio | 15 % |

Normalisation bitrate par codec : AV1 × 3.0, HEVC × 2.0, VP9 × 1.8, x264 × 1.0 — comparaison équitable entre un x264 8 Mbps et un HEVC 4 Mbps.

**Décisions disponibles** :

- `keep_new` — remplacer l'existant par le nouveau fichier ; l'ancienne version est déplacée dans `.sandbox/anciennes_versions/`.
- `keep_old` — conserver l'existant ; le nouveau fichier est automatiquement déplacé dans `.sandbox/rejets_doublons/` et **ne sera plus re-proposé** lors des traitements suivants.
- `sandbox` — déplacer le nouveau dans `.sandbox/` pour décision ultérieure.

Le bouton de transfert reste **grisé** tant que tous les conflits ne sont pas tranchés.

### Hardlinks et seeding

Pour préserver le seeding BitTorrent après transfert, CineOrg crée un **hardlink** dans `downloads/` pointant vers le nouveau fichier dans `storage/`. Le client torrent voit toujours le fichier à son chemin d'origine, sans doubler l'occupation disque.

- **TTL configurable** via `CINEORG_HARDLINK_RETENTION_DAYS` (défaut : 30 jours).
- **Cross-device** géré : si `downloads/` et `storage/` sont sur des volumes différents, la création échoue silencieusement sans interrompre le transfert.
- **Purge quotidienne** via un timer systemd (fichiers dans `deploy/`).
- **Re-scan évité** : le scanner ignore les fichiers avec `st_nlink > 1`.

> 📖 Installation du timer et détails : [docs/hardlinks.md](docs/hardlinks.md).

### Sandbox

Le répertoire `.sandbox/` (même volume que `storage/`) regroupe tous les fichiers mis de côté, organisés en sous-dossiers selon leur origine :

| Sous-dossier | Contenu |
|---|---|
| `orphans/` | Fichiers storage détectés sans symlink les référençant |
| `anciennes_versions/` | Anciennes versions remplacées lors d'un « Garder le nouveau » |
| `rejets_doublons/` | Nouveaux fichiers rejetés lors d'un « Garder l'ancien » |

Les fichiers déplacés manuellement à la racine du sandbox apparaissent en catégorie **Autre**.

- Déplacement non destructif (l'arborescence d'origine est préservée).
- Les fichiers dans `rejets_doublons/` ne sont plus re-proposés lors des traitements suivants (le scanner les ignore).
- Réinjection possible via le workflow (scan → match → transfer) pour les fichiers valables (restreint à la machine maître).

## Notes et évaluations

CineOrg peut enrichir votre vidéothèque avec les notes et évaluations des films et séries depuis deux sources complémentaires.

### Notes TMDB

Les notes TMDB (`vote_average` et `vote_count`) sont automatiquement récupérées :
- **pour les films** : lors de la validation, via l'API TMDB ;
- **pour les séries** : lors du transfert d'un nouvel épisode (pont TVDB → TMDB par recherche titre+année) puis également lors de la commande `enrich-series` pour les séries déjà présentes en base.

Pour enrichir les films existants qui n'ont pas encore leurs notes :

```bash
# Enrichir les 100 premiers films sans notes
uv run cineorg enrich-ratings

# Enrichir un nombre spécifique de films
uv run cineorg enrich-ratings --limit 500
```

Pour enrichir les séries existantes (poster + notes TMDB + IMDb + créateurs + casting) :

```bash
# Enrichir les séries dont le poster, vote_average ou director est manquant
uv run cineorg enrich-series

# Forcer le re-enrichissement de toutes les séries
uv run cineorg enrich-series --force --limit 200
```

`enrich-series` lit aussi le cache IMDb local (s'il a été importé via `imdb import`) pour peupler `imdb_rating` et `imdb_votes` directement après avoir récupéré l'`imdb_id` via TMDB — pas besoin de relancer `imdb sync` derrière.

**Note** : Ces commandes utilisent l'API TMDB et respectent le rate limiting (0.25 s entre chaque appel pour les films, 0.3 s pour les séries).

### Notes IMDb

CineOrg peut également importer les notes IMDb depuis les [datasets publics IMDb](https://www.imdb.com/interfaces/). Ces datasets contiennent les notes de millions de titres et sont mis à jour quotidiennement.

#### Importer les notes IMDb

```bash
# Télécharger et importer le dataset title.ratings (~6 Mo compressé)
uv run cineorg imdb import

# Forcer le re-téléchargement même si le fichier est récent
uv run cineorg imdb import --force
```

Le fichier est téléchargé dans `.cache/imdb/` et importé dans la table `imdb_ratings` de la base de données locale. L'import ne sera refait que si le fichier a plus de 7 jours.

#### Synchroniser avec les films et les séries

Une fois les notes IMDb importées, vous pouvez les associer aux films **et aux séries** de votre vidéothèque :

```bash
# Synchroniser films + séries ayant un imdb_id mais pas de note IMDb (défaut)
uv run cineorg imdb sync

# Limiter le nombre d'entrées à synchroniser (par cible)
uv run cineorg imdb sync --limit 50

# Cibler uniquement les films
uv run cineorg imdb sync --target movies

# Cibler uniquement les séries
uv run cineorg imdb sync --target series
```

**Prérequis** : Les entrées doivent avoir un `imdb_id` en base. Pour les films, il est récupéré via `/movie/{id}/external_ids` de TMDB lors de l'enrichissement. Pour les séries, il est récupéré soit lors du transfert d'un nouvel épisode (workflow), soit via `enrich-series` (qui lit aussi le cache IMDb dans la foulée).

#### Statistiques du cache IMDb

```bash
# Afficher le nombre d'enregistrements et la date de dernière mise à jour
uv run cineorg imdb stats
```

**Avantages de l'approche IMDb :**
- **Aucun appel API** : Les notes sont stockées localement
- **Très rapide** : Lookup instantané par ID
- **Complet** : Le dataset contient ~1.3 million de titres avec notes

## Commandes

### Afficher la configuration

```bash
uv run cineorg info
```

### Traiter les nouveaux téléchargements

```bash
# Scanner et traiter tous les fichiers
uv run cineorg process

# Traiter uniquement les films
uv run cineorg process --filter movies

# Traiter uniquement les séries
uv run cineorg process --filter series

# Mode simulation (sans modification)
uv run cineorg process --dry-run
```

### Gestion des validations

```bash
# Voir les fichiers en attente
uv run cineorg pending

# Validation interactive (un par un)
uv run cineorg validate manual

# Valider un fichier spécifique par son ID
uv run cineorg validate file <ID>

# Auto-valider tous les fichiers éligibles
uv run cineorg validate auto

# Afficher et exécuter le batch de transferts
uv run cineorg validate batch
```

Lors de la validation manuelle, vous pouvez :
- Sélectionner un candidat proposé (avec synopsis, réalisateur, acteurs)
- Rechercher manuellement par titre
- Entrer un ID IMDB/TMDB/TVDB directement
- Passer le fichier pour plus tard
- Marquer comme "corbeille"

### Importer une vidéothèque existante

```bash
# Importer depuis le répertoire configuré
uv run cineorg import

# Importer depuis un répertoire spécifique
uv run cineorg import /chemin/vers/videotheque

# Mode simulation
uv run cineorg import --dry-run
```

### Peupler la base de données séries

La commande `populate-series` scanne les symlinks dans `video/Séries/` pour créer les entrées séries et épisodes en base de données. Les cibles des symlinks sont résolues pour stocker le chemin physique (`file_path`) de chaque épisode.

```bash
# Simulation (affiche ce qui serait créé sans modifier la base)
uv run cineorg populate-series --dry-run

# Peupler depuis le video_dir configuré
uv run cineorg populate-series

# Peupler depuis un répertoire spécifique
uv run cineorg populate-series /chemin/vers/video

# Limiter à 50 séries (utile pour tester)
uv run cineorg populate-series --limit 50
```

**Fonctionnement :**

1. **Découverte** : Parcourt récursivement `video/Séries/` (toutes catégories : Séries TV, Animation, Mangas, etc.) et détecte les dossiers contenant un sous-dossier `Saison XX`.

2. **Parsing** : Extrait le titre et l'année depuis le nom du dossier série (ex: `Breaking Bad (2008)` → titre "Breaking Bad", année 2008). Les dossiers sans année sont acceptés.

3. **Épisodes** : Pour chaque fichier vidéo dans les `Saison XX/`, parse le pattern `SxxExx` et le titre d'épisode (format CineOrg : `Titre - S01E01 - Titre Episode - MULTi ...`).

4. **Déduplication** : Vérifie l'existence en base par titre+année (séries) et series_id+saison+épisode (épisodes) avant insertion.

**Note** : Cette commande ne fait aucun appel API. L'enrichissement TVDB pourra être fait séparément, comme `enrich-ratings` pour les films.

### Enrichissement

Après un import, enrichir les fichiers avec les métadonnées API. Chaque commande est indépendante et peut être relancée sans effet de bord :

```bash
# Recherche TMDB/TVDB pour associer les films/séries sans ID API
uv run cineorg enrich

# Notes TMDB (vote_average, vote_count)
uv run cineorg enrich-ratings --limit 100

# IMDb IDs (via /movie/{id}/external_ids TMDB)
uv run cineorg enrich-imdb-ids

# Collections TMDB (saga, franchise)
uv run cineorg enrich-collections

# Credits des films (réalisateur, casting)
uv run cineorg enrich-movies-credits

# Enrichissement complet des séries (poster, genres, créateurs, casting)
uv run cineorg enrich-series

# TVDB IDs pour les séries déjà en DB
uv run cineorg enrich-tvdb-ids

# Titres des épisodes via TVDB
uv run cineorg enrich-episode-titles

# Métadonnées techniques (résolution, codecs, langues) via mediainfo
uv run cineorg enrich-tech
```

Toutes les commandes acceptent `--limit N` pour limiter le nombre d'éléments traités (utile pour respecter les quotas API ou tester). Le rate limiting TMDB est de 0.25 s entre appels (4 req/s), et 0.3 s pour les séries TMDB.

### Gestion des notes IMDb

```bash
# Télécharger et importer les notes IMDb
uv run cineorg imdb import

# Synchroniser les notes avec les films et les séries en base
uv run cineorg imdb sync

# Afficher les statistiques du cache IMDb
uv run cineorg imdb stats
```

Voir la section [Notes IMDb](#notes-imdb) pour plus de détails.

### Maintenance

```bash
# Vérifier l'intégrité de la vidéothèque
uv run cineorg check

# Vérifier avec validation des hash (plus lent)
uv run cineorg check --verify-hash

# Rapport au format JSON
uv run cineorg check --json
```

### Nettoyage et réorganisation

La commande `cleanup` détecte et corrige tous les problèmes structurels du répertoire `video/` en une seule passe : symlinks cassés, symlinks mal placés (mauvais genre/subdivision), répertoires surchargés non subdivisés, et répertoires vides résiduels.

**Scope :** Seuls les symlinks dans `video/` sont affectés — les fichiers physiques dans `storage/` ne sont jamais touchés.

```bash
# Analyser sans modifier (rapport uniquement)
uv run cineorg cleanup

# Analyser un répertoire spécifique
uv run cineorg cleanup /chemin/vers/video

# Exécuter les corrections
uv run cineorg cleanup --fix

# Exécuter sans réparer les symlinks cassés
uv run cineorg cleanup --fix --skip-repair

# Exécuter sans subdiviser les répertoires surchargés
uv run cineorg cleanup --fix --skip-subdivide

# Ajuster le score minimum pour l'auto-réparation (défaut: 90%)
uv run cineorg cleanup --fix --min-score 85
```

**Étapes du nettoyage :**

1. **Symlinks cassés** : Détection via l'index de fichiers et réparation automatique si un candidat est trouvé avec un score suffisant (≥ 90% par défaut).

2. **Symlinks mal placés** : Pour chaque symlink valide, le chemin attendu est recalculé à partir des métadonnées en base (genre du film, type de série). Si le symlink est dans le mauvais répertoire, il est déplacé et la base de données est mise à jour.

3. **Répertoires surchargés** : Les répertoires contenant plus de 50 symlinks sont automatiquement subdivisés en plages alphabétiques (ex: `Aa-Am`, `An-Az`). Les articles (Le, La, The...) sont ignorés pour le tri.

4. **Répertoires vides** : Suppression bottom-up des répertoires vides laissés après les déplacements.

**Exemple de rapport :**

```
        Rapport de nettoyage
┏━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━━━━━━┓
┃ Catégorie              ┃ Nombre ┃ Détails       ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━━━━━┩
│ Symlinks cassés        │      3 │ 2 réparables  │
│ Symlinks mal placés    │      5 │               │
│ Répertoires surchargés │      1 │ Action (67)   │
│ Répertoires vides      │      8 │               │
└────────────────────────┴────────┴───────────────┘

Pour corriger : cineorg cleanup --fix
```

### Regroupement par préfixe de titre

La commande `regroup` analyse les répertoires de symlinks pour détecter les fichiers partageant un préfixe de titre récurrent, puis les regroupe dans des sous-répertoires dédiés.

```bash
# Analyser les préfixes récurrents (mode dry-run avec arborescence projetée)
uv run cineorg regroup

# Analyser un répertoire spécifique
uv run cineorg regroup /chemin/vers/video

# Ajuster le seuil minimum de fichiers par groupe (défaut: 3)
uv run cineorg regroup --min-count 4

# Exécuter les regroupements (crée les sous-répertoires et déplace les fichiers)
uv run cineorg regroup --fix

# Spécifier le répertoire storage correspondant
uv run cineorg regroup --fix --storage-dir /chemin/vers/storage
```

**Fonctionnement :**

1. **Scan récursif** : Parcourt tous les répertoires contenant des fichiers médias.

2. **Extraction des préfixes** : Pour chaque fichier, le titre est extrait (avant l'année entre parenthèses), l'article est retiré, et le premier mot est utilisé comme clé de regroupement.

3. **Fusion des variantes** : Les clés partageant un préfixe commun de 4+ caractères sont fusionnées sous le préfixe le plus court. Par exemple : "Amant", "Amants", "Amante" → regroupés sous "Amant".

4. **Filtrage** : Seuls les groupes atteignant le seuil minimum (3 fichiers par défaut) sont proposés. Les fichiers déjà dans un sous-répertoire de préfixe sont ignorés.

**Exemple de sortie (mode analyse) :**

```
Modifications projetees dans Films/Drame/A-Ami/ :
  Films/Drame/A-Ami/
  ├── American/ (nouveau)
  │   ├── American Beauty (1999) MULTi HEVC 1080p.mkv <- deplace
  │   ├── American History X (1998) MULTi HEVC 1080p.mkv <- deplace
  │   ├── American Son (2019) MULTi x264 1080p.mkv <- deplace
  │   └── American Translation (2011) FR HEVC 1080p.mkv <- deplace
  └── Amant/ (nouveau)
      ├── L'Amant (1992) FR HEVC 1080p.mkv <- deplace
      ├── L'Amante (2020) FR HEVC 1080p.mkv <- deplace
      └── Les Amants (1958) FR HEVC 1080p.mkv <- deplace

Total: 2 groupe(s), 7 fichier(s) a deplacer

Pour executer : cineorg regroup --fix
```

**Scope :** En mode `--fix`, les fichiers sont déplacés dans `video/` (symlinks) **et** dans `storage/` (fichiers physiques). Les symlinks sont recréés pour pointer vers le nouvel emplacement dans storage.

### Réparation des symlinks cassés

La commande `repair-links` détecte les symlinks cassés dans `video/` et recherche automatiquement les fichiers correspondants dans `storage/` grâce à une recherche floue intelligente.

```bash
# Scanner tout video/ en mode interactif
uv run cineorg repair-links

# Scanner un répertoire spécifique
uv run cineorg repair-links /chemin/vers/Films/Drame

# Mode automatique : répare si score >= 90%
uv run cineorg repair-links --auto

# Mode simulation (sans modification)
uv run cineorg repair-links --auto --dry-run

# Ajuster le score minimum de recherche (défaut: 50%)
uv run cineorg repair-links --min-score 60
```

**Fonctionnement :**

1. **Indexation** : Au premier lancement, un index des fichiers vidéo est construit et mis en cache (`~/.cineorg/file_index.json`). Le cache est valide 24h.

2. **Recherche progressive** : Pour chaque symlink cassé, la recherche se fait d'abord dans le même genre, puis le même type (Films/Séries), puis toute la base.

3. **Scoring** : La similarité est calculée en comparant les titres (extraction du titre et de l'année, suppression des infos techniques).

4. **Affichage** :
   - `✓` vert : symlink réparé avec succès
   - `✗` rouge : aucun candidat trouvé
   - `~` jaune : candidat trouvé mais score insuffisant

**Mode interactif** : Sans `--auto`, chaque symlink est présenté avec ses candidats et vous pouvez choisir l'action (réparer, supprimer, ignorer).

### Consolidation des fichiers externes

Si certains symlinks dans `storage/` pointent vers des volumes externes (NAS secondaire, disque USB), la commande `consolidate` permet de rapatrier ces fichiers dans le stockage principal.

```bash
# Lister les symlinks vers des volumes externes
uv run cineorg consolidate

# Scanner un répertoire spécifique
uv run cineorg consolidate /chemin/vers/storage/Films

# Rapatrier les fichiers accessibles
uv run cineorg consolidate --execute

# Mode simulation
uv run cineorg consolidate --execute --dry-run
```

**Cas d'usage** : Vous avez déplacé des fichiers sur un NAS externe pour libérer de l'espace. Plus tard, vous voulez les récupérer sur le stockage principal.

### Renommage canonique

La commande `rename-canonical` renomme les fichiers physiques et les symlinks selon le titre canonique stocké en base. Utile après l'import d'une vidéothèque existante ou quand des fichiers ont gardé leur nom de release scene malgré une association TMDB correcte.

```bash
# Dry-run sur un film précis
uv run cineorg rename-canonical --movie-id 84

# Dry-run depuis un cache de scan d'associations suspectes (page /quality/suspicious)
uv run cineorg rename-canonical --from-cache logs/quality_scan_cache.json --limit 50

# Exécution réelle
uv run cineorg rename-canonical --from-cache logs/quality_scan_cache.json --execute --limit 50
```

**Fonctionnement** :

1. Charge chaque `MovieModel` cible et son fichier physique.
2. Extrait les métadonnées techniques via mediainfo.
3. Génère le nom cible via `RenamerService` (format standardisé).
4. Compare avec le nom actuel — skip si identique.
5. Vérifie l'absence de conflit à la destination.
6. En mode `--execute` : `os.rename()` dans `storage/`, recrée le symlink `video/`, met à jour `file_path`/`symlink_path` en DB.

**Préservation du seeding** : `os.rename()` conserve l'inode, donc les hardlinks dans `downloads/` (voir section [Hardlinks et seeding](#hardlinks-et-seeding)) restent valides et le client torrent continue de servir le fichier.

**Sortie** : table Rich listant pour chaque film son statut (`renamed` / `already_canonical` / `conflict` / `file_missing` / `error`) avec le nom actuel et le nom cible.

### Reclassement des courts-métrages

La commande `reclassify-shorts` identifie les films de la base dont la durée est inférieure ou égale au seuil configuré (`short_film_duration_threshold_seconds`, défaut 900 s / 15 min) et déplace leur symlink `video/` vers la nouvelle hiérarchie `Films/Courts/{franchise}/`. La franchise est dérivée du champ `collection_name` (collection TMDB) ; les courts sans collection vont sous `Films/Courts/Divers/`.

```bash
# Dry-run (défaut) : liste les candidats sans rien modifier
uv run cineorg reclassify-shorts

# Application : déplace les symlinks et marque is_short=True en DB
uv run cineorg reclassify-shorts --no-dry-run
```

**Périmètre** :

- Seuls les symlinks dans `video/` sont déplacés ; le storage physique n'est jamais touché (les fichiers conservent leur emplacement actuel).
- Les films sous l'arborescence `Séries/` ou `Series/` sont systématiquement ignorés (un épisode court reste une série, jamais un court-métrage).
- Les films déjà marqués `is_short=True` ou déjà au bon emplacement sont ignorés (commande idempotente).

**Sortie** : tableau Rich listant titre, durée, franchise et destination. En mode `--no-dry-run`, un résumé final indique le nombre de symlinks déplacés et d'erreurs éventuelles (destination déjà occupée, symlink source illisible, etc.).

### Collections locales (regroupement manuel)

La sous-commande `collections` regroupe les courts-métrages qui ne sont pas associés à une collection TMDB officielle (cartoons Hanna-Barbera, courts de festival, séries de niche, etc.) en collections locales nommées. Le routage `Films/Courts/{franchise}/` utilise alors le nom de la collection locale en fallback du `collection_name` TMDB.

```bash
# Lister les collections locales existantes (+ nombre de films par collection)
uv run cineorg collections list

# Voir les suggestions automatiques (groupes de courts orphelins par préfixe de titre commun)
uv run cineorg collections suggest

# Créer les collections suggérées et rattacher les films
uv run cineorg collections suggest --no-dry-run

# Puis déplacer les symlinks vers les nouveaux dossiers de franchise
uv run cineorg reclassify-shorts --no-dry-run
```

**Fonctionnement de `suggest`** :

1. Liste les films `is_short=True` sans `collection_name` TMDB ni `local_collection_id`.
2. Extrait le préfixe sur 2 mots de chaque titre (insensible à la casse).
3. Regroupe les films partageant le même préfixe ; ne conserve que les groupes d'au moins 2 films.
4. Affiche un tableau avec nom suggéré, nombre de films et exemples.
5. En `--no-dry-run` : crée chaque collection (ou réutilise si elle existe déjà par nom), assigne les films via `local_collection_id` et invite à relancer `reclassify-shorts` pour déplacer les symlinks.

**Priorité de routage** pour `Films/Courts/{franchise}/` :
1. `Movie.collection_name` (collection TMDB officielle)
2. `Movie.local_collection_name` (collection locale assignée)
3. `"Divers"` si aucune des deux

`ShortReclassifier` détecte automatiquement les drifts : un court déjà marqué `is_short=True` sous `Films/Courts/Divers/` mais à qui on assigne une collection locale sera proposé pour déplacement vers `Films/Courts/{collection}/` au prochain `reclassify-shorts`.

**Vue bibliothèque** : la page `/library/collections` liste à la fois les collections TMDB officielles et les collections locales (badge orange « Locale » sur la carte). Cliquer sur une collection locale ouvre `/library/collections/local/{id}` qui présente la même grille de films que pour une saga TMDB.

### Suppression d'une fiche obsolète

Quand deux fiches DB pointent vers le même film (ex. une complète avec son fichier + une incomplète sans `file_path`, ou une fiche dont le fichier a été déplacé manuellement), on veut souvent supprimer la fiche en trop sans toucher au fichier physique.

**Depuis l'UI** : sur la page détail d'un film ou d'une série (accessible depuis la machine maître uniquement, c'est-à-dire `127.0.0.1`/`localhost`), un bouton rouge discret « Supprimer la fiche » à côté de « Corriger » et « Éditer » envoie la fiche en corbeille via `/library/delete-batch`. Le symlink vidéo associé est supprimé mais le fichier storage est conservé. Pour une série, tous les épisodes sont également déplacés.

**Restauration** : depuis `/maintenance/trash` tant que la corbeille n'a pas été vidée.

### Scan des fichiers manquants

La commande `cineorg check-missing-files` balaye la base de données pour détecter les fiches dont le `file_path` ne pointe plus sur un fichier existant. Utile quand des fichiers ont été supprimés/déplacés manuellement et qu'on tombe sur le bouton « Visionner » qui indique fichier absent.

```bash
# Dry-run par défaut : liste les fiches orphelines sans rien modifier
uv run cineorg check-missing-files

# Idem + cherche chaque fiche dans les symlinks vivants de video_dir
# (basename exact) et affiche les candidats trouvés sans modifier la DB
uv run cineorg check-missing-files --resolve

# Idem + réécrit file_path en DB quand un seul candidat est trouvé
# (filesystem non touché — utile quand le fichier a juste été déplacé)
uv run cineorg check-missing-files --repair

# Envoyer les fiches encore orphelines en corbeille (réversible via /maintenance/trash)
uv run cineorg check-missing-files --prune

# Combinable : répare ce qui peut l'être, puis purge les restantes
uv run cineorg check-missing-files --repair --prune
```

**Workflow type** quand `--resolve` détecte des candidats :
1. Lancer `--resolve` pour voir la colonne « Candidat trouvé ».
2. Si chaque fiche orpheline a exactement 1 candidat (cas normal d'un fichier déplacé manuellement), relancer en `--repair`.
3. Pour les fiches ambiguës (plusieurs candidats), les traiter manuellement via le bouton « Supprimer la fiche » + nouveau scan.

**Stratégie** : la recherche ne scanne que `video_dir`, car le signal le plus fiable de la position « live » d'un film dans la bibliothèque est un symlink vivant qui pointe vers lui. La cible storage du symlink devient le nouveau `file_path` en DB. Un fichier qui serait dans `storage_dir` sans symlink correspondant dans `video_dir` n'est plus accessible côté bibliothèque — il vaut mieux le `--prune` puis ré-importer.

Le scan couvre `MovieModel` et `EpisodeModel`. Les fiches sans `file_path` (incomplètes) sont ignorées : elles ne sont pas « orphelines », simplement non-rattachées à un fichier — utiliser le bouton « Supprimer la fiche » sur la page détail pour les nettoyer.

### Migration depuis anciens NAS

La sous-commande `migrate-nas` migre des fichiers vidéo depuis d'anciens volumes (vieux NAS, disques USB) vers le nouveau NAS, en filtrant par note minimale combinée IMDb / TMDB / personnelle. Elle préserve la source (pas de `--remove-source-files`), vérifie l'intégrité xxh3_64 source/destination après chaque copie, et swappe atomiquement les symlinks vers la nouvelle destination.

**Trois étapes séparées** :

```bash
# 1. Construire le plan (lecture seule)
uv run cineorg migrate-nas plan \
    --source /mnt/old_nas/Vidéos \
    --output ./migration/plan.json \
    --csv-dir ./migration/review \
    --threshold 6.0

# 2. Exécuter les transferts (reprenable)
uv run cineorg migrate-nas apply ./migration/plan.json

# 3. Suivre l'avancement
uv run cineorg migrate-nas status ./migration/plan.json
```

**Phase plan** : parcourt l'arborescence source (symlinks ou fichiers physiques), parse chaque nom de fichier via guessit, recherche l'œuvre en base CineOrg et calcule sa note retenue selon `max(imdb_rating, vote_average, personal_rating × 2)`. Chaque fichier est classé dans un *bucket* :

| Bucket | Sens |
|---|---|
| `MIGRATE` | Note ≥ seuil et destination calculable — sera transféré. |
| `LOW_RATED` | Note < seuil — ignoré (à revoir manuellement). |
| `UNRATED` | Œuvre absente de la base ou aucune note — ignoré. |
| `NEEDS_VALIDATION` | Mode raw uniquement : match TMDB/TVDB ambigu — à retraiter via `process`. |
| `BROKEN` | Symlink brisé même après recherche dans `--alt-root`. |
| `ALREADY_ON_DESTINATION` | Cible déjà sur le nouveau NAS — rien à faire. |
| `NOT_SYMLINK` | Mode symlinks uniquement : fichier physique signalé (utilisez `--include-raw` pour le traiter). |

Le plan est écrit en JSON (versionné, désérialisable) et accompagné de CSV de revue (`low_rated.csv` / `unrated.csv` / `broken.csv` / `needs_validation.csv` en mode raw) listant `symlink_path`, note, source, et top candidats TMDB/TVDB sérialisés JSON pour les ambigus.

**Phase apply** : pour chaque item `MIGRATE` non encore `COMMITTED` dans le state store, lance `rsync -a --partial --inplace --bwlimit=NM` avec retry sur paliers de bande passante (par défaut **25 → 20 → 15 → 10 → 5 MB/s**). Vérifie ensuite le hash xxh3_64 source/destination ; en cas de mismatch, la destination est supprimée et la source reste intacte. Si OK, le symlink est swappé via `os.symlink` + `os.replace` (atomique sur même filesystem) et l'item est marqué `COMMITTED`.

Le state store est un journal SQLite local (par défaut `<plan>.json.state.sqlite`) qui suit chaque item via les statuts `PENDING` → `COPYING` → `COPIED` → `VERIFIED` → `COMMITTED` (ou `FAILED_COPY` / `FAILED_VERIFY` / `FAILED_OTHER`). Une exécution interrompue peut être relancée : seuls les items non `COMMITTED` sont retraités, et les items dont la destination existe déjà avec le bon hash sont finalisés sans re-rsync.

**Options principales** :

- `--source PATH` : racine de scan (anciens NAS montés en lecture).
- `--output PATH` : chemin du plan JSON.
- `--csv-dir PATH` : répertoire des CSV de revue (omis = pas de CSV).
- `--alt-root PATH` (multi) : racines alternatives où retrouver les cibles brisées (utile quand un fichier physique a été déplacé sur un autre disque).
- `--threshold FLOAT` : note minimale (échelle 0-10), défaut `6.0`.
- `--include-raw / --no-include-raw` : active le mode raw (voir ci-dessous), défaut `--no-include-raw`.
- `--state-store PATH` (apply / status) : journal SQLite custom.

#### Mode raw (`--include-raw`)

Pour les vieux NAS **sans couche symlinks** (fichiers vidéo physiques à plat sous `Films/`, `Séries/`, `Animations/`), le mode symlinks pur classe tout en `NOT_SYMLINK` (terminal). Le mode raw active une chaîne d'identification automatique :

1. **Scanner** : détecte les fichiers physiques (`is_symlink=False`).
2. **Matcher** : interroge TMDB (films) ou TMDB+TVDB (séries) avec scoring 85 % (parité workflow standard). Score < 85 % ou candidats trop serrés (gap < 5 points) → `NEEDS_VALIDATION`.
3. **Fetcher** : récupère `vote_average` depuis l'API pour le match retenu → bucket selon seuil.
4. **Plan canonique** : pour les `MIGRATE`, le `destination_path` reste `null` dans le plan (calculé à l'apply via `OrganizerService` + `RenamerService` après insertion DB).

À l'**apply** en mode raw, pour chaque item :

1. Insertion/upsert `Movie` ou `Series` en DB (lookup par `tmdb_id`/`tvdb_id` puis fetch + `save` si absent).
2. Pour les séries : `Episode` synthétique inséré (saison/épisode parsés depuis le filename) — titre déféré à `enrich-episode-titles`.
3. Calcul destination canonique via `OrganizerService.get_movie_destination` (films) ou `get_series_destination` (séries).
4. `rsync` + verify hash xxh3_64 (parité mode symlinks).
5. **Création du symlink** dans `video/` canonique (au lieu de swap d'un symlink existant).
6. **Suppression du fichier source** physique (différence majeure avec le mode symlinks). La source est supprimée uniquement après que le hash destination ait été vérifié — irrécupérable, mais sans risque de perte.

Les items `NEEDS_VALIDATION` sont écrits dans `needs_validation.csv` avec leurs top candidats TMDB/TVDB sérialisés JSON. Pour les retraiter : lancer le workflow `process` standard sur ces fichiers (validation interactive).

**Différences mode raw vs mode symlinks** :

| Aspect | Mode symlinks | Mode raw |
|---|---|---|
| Source typique | NAS au format CineOrg (video → storage) | Vieux NAS pré-CineOrg (fichiers à plat) |
| Identification œuvre | DB CineOrg (œuvre déjà importée) | TMDB/TVDB API (matching) |
| Insert DB pendant apply | Non (œuvre déjà en DB) | Oui (Movie/Series + Episode si série) |
| Source après transfert | Intacte | Supprimée après verify hash |
| Swap symlink | Oui (sur le NAS source) | Non (création symlink dans nouveau video/) |
| Items ambigus | N/A | `NEEDS_VALIDATION` → CSV pour `process` |

**Sécurité** :
- En mode symlinks : `apply` n'efface jamais la source.
- En mode raw : la source est supprimée **uniquement** après verify hash xxh3_64. En cas de mismatch, la destination est supprimée et la source reste intacte — `FAILED_VERIFY` dans le state store.
- Le state store SQLite est reprenable dans les deux modes : un crash mid-flight ne perd pas de données.

#### `migrate-nas review` — Review interactive des items en attente

Après `migrate-nas plan`, les items qui n'atterrissent pas dans le bucket
MIGRATE (4 buckets : needs_validation, unrated, low_rated, already_in_library)
sont en attente d'arbitrage. La commande `review` ouvre une boucle CLI
interactive pour décider par item.

```bash
uv run python -m src.main migrate-nas review migration/plan.json
uv run python -m src.main migrate-nas review migration/plan.json --bucket needs_validation
uv run python -m src.main migrate-nas review migration/plan.json --restart  # ignore decisions précédentes
```

**Actions par bucket :**

| Bucket | Touches | Description |
|---|---|---|
| **needs_validation** | a / 1-5 / s / r / k / w / q | accept top, pick N, search TMDB live, reject, keep skip, web defer, quit |
| **unrated** | m / k / w / q | migrate-anyway, keep skip, web, quit |
| **low_rated** | m / d / k / w / q | migrate-anyway, **delete-source-after-commit (avec confirmation)**, keep skip, web, quit |
| **already_in_library** | a / k / r / d / w / q | accept reco DuplicateDetector, keep dest, replace dest, delete source, web, quit |

Les décisions sont persistées dans `<plan>.state.sqlite` (table `migration_decisions`).
Reprenable via `--resume` (par défaut). Les items deferred-to-web sont arbitrés sur
la page `/migration/review?plan=<chemin>`.

#### `migrate-nas apply` (étendu)

Désormais, `apply` consulte les décisions review en plus du bucket MIGRATE.
Les items APPROVED des 4 buckets review sont hydratés (`item.match.tmdb_id`
remplacé par la décision) et transférés via `raw_finalizer`.

```bash
# Workflow complet
uv run python -m src.main migrate-nas plan --source /media/wd10-1 --output migration/plan.json --csv-dir migration/review --include-raw
uv run python -m src.main migrate-nas review migration/plan.json
uv run python -m src.main migrate-nas apply migration/plan.json
```

#### Page web `/migration/review`

Pour les items difficiles (besoin de comparaison visuelle), la page web propose :
- Liste filtrable (par bucket, par statut décision)
- Overlay détail avec poster TMDB + 5 candidats + recherche live
- Pour `already_in_library` : comparaison qualité côte-à-côte

### Purge des hardlinks

La commande `purge-hardlinks` supprime les hardlinks de seeding expirés (TTL `CINEORG_HARDLINK_RETENTION_DAYS`, défaut 30 jours). Elle est généralement déclenchée automatiquement par un timer systemd, mais peut être lancée manuellement :

```bash
# Purger les hardlinks expirés
uv run cineorg purge-hardlinks

# Simulation (aucune modification)
uv run cineorg purge-hardlinks --dry-run

# Forcer la purge de tous les hardlinks (ignore expires_at)
uv run cineorg purge-hardlinks --force
```

Les fichiers physiques dans `storage/` ne sont **jamais** touchés. Seul le hardlink dans `downloads/` est supprimé, et les dossiers parents vides sont nettoyés ascendant jusqu'à `downloads_dir`.

**Installation du timer systemd** (purge quotidienne automatique) :

```bash
sudo cp deploy/cineorg-purge.service /etc/systemd/system/
sudo cp deploy/cineorg-purge.timer   /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cineorg-purge.timer
```

> 📖 Détails et diagnostic : [docs/hardlinks.md](docs/hardlinks.md).

## Format de nommage

### Films

```
Titre (Année) Langue Codec-Audio Codec-Video Résolution.ext
```

Exemples :
- `Inception (2010) FR DTS-HD MA HEVC 2160p.mkv`
- `Matrix (1999) EN DTS H264 1080p.mkv`
- `Amélie (2001) FR AAC H264 720p.mp4`

### Séries

```
Titre (Année) - SxxExx - Titre Episode - Langue Codec-Audio Codec-Video Résolution.ext
```

Exemples :
- `Breaking Bad (2008) - S01E01 - Pilot - EN AAC H264 720p.mkv`
- `Game of Thrones (2011) - S08E06 - The Iron Throne - FR DTS HEVC 1080p.mkv`

## Extensions supportées

`.mkv`, `.mp4`, `.avi`, `.mov`, `.wmv`, `.flv`, `.webm`, `.m4v`, `.mpg`, `.mpeg`, `.ts`, `.vob`

## Fichiers ignorés

Les fichiers contenant ces termes sont automatiquement ignorés :
- `sample`, `trailer`, `preview`, `extras`
- `behind the scenes`, `deleted scenes`, `featurette`
- `interview`, `bonus`

## Obtenir les clés API

### TMDB (films)

1. Créer un compte sur [themoviedb.org](https://www.themoviedb.org/)
2. Aller dans Paramètres → API
3. Demander une clé API (usage personnel)
4. Copier la clé "API Key (v3 auth)" ou le "Read Access Token (v4)"

### TVDB (séries)

1. Créer un compte sur [thetvdb.com](https://thetvdb.com/)
2. Aller dans [API Information](https://thetvdb.com/api-information)
3. Créer un projet et récupérer l'API Key

## Options globales

```bash
# Mode verbeux (plus de détails)
uv run cineorg -v process
uv run cineorg -vv process  # Encore plus verbeux

# Mode silencieux (erreurs uniquement)
uv run cineorg -q process
```

## Interface web

CineOrg dispose d'une interface web complète (FastAPI + Jinja2 + HTMX) permettant de parcourir la vidéothèque, filtrer et rechercher des contenus, consulter les fiches détaillées, lancer le traitement des nouveaux fichiers et effectuer la maintenance.

La barre de navigation donne accès à toutes les sections : **Accueil**, **Traitement**, **Validation**, **Transfert**, **Bibliothèque**, **Maintenance** et **Configuration**.

### Lancement du serveur

```bash
# Lancement standard (accessible depuis le réseau local sur le port 8000)
uv run cineorg serve

# Options disponibles
uv run cineorg serve --port 9000       # Port personnalisé
uv run cineorg serve --reload          # Rechargement automatique (développement)
uv run cineorg serve --host 127.0.0.1  # Restreindre à la machine locale
```

L'interface est accessible à `http://localhost:8000` (ou `http://<IP-du-serveur>:8000` depuis un autre poste du réseau local).

### Tableau de bord

> ![Tableau de bord](docs/screenshots/dashboard.png)

La page d'accueil (`/`) affiche un tableau de bord avec les statistiques de la vidéothèque :

- Nombre de **films** en base
- Nombre de **séries** et d'**épisodes**
- Nombre de fichiers **en attente de validation**

### Bibliothèque

> ![Bibliothèque — grille de jaquettes](docs/screenshots/library-grid.png)

La page `/library` affiche l'ensemble des films et séries sous forme de grille de jaquettes avec pagination (48 éléments par page). Chaque carte affiche :

- La **jaquette** TMDB (ou un placeholder si absente)
- Le **titre** et l'**année**
- Un badge **Film** ou **Série**
- La **note IMDb** si disponible

Un clic sur une carte ouvre la fiche détaillée du contenu.

### Filtres et recherche

> ![Filtres actifs avec cartouches](docs/screenshots/library-filters.png)

La barre de filtres en haut de la bibliothèque permet de combiner librement plusieurs critères. Tous les filtres sont interactifs via HTMX : la grille se met à jour sans rechargement de page.

| Filtre | Description |
|--------|-------------|
| **Recherche** | Par titre (défaut) ou titre + synopsis (mode « Titre + Synopsis ») |
| **Type** | Tous, Films, Séries, Courts (voir [Courts-métrages dans la bibliothèque](#courts-métrages-dans-la-bibliothèque)) |
| **Genre** | Filtrer par genre (Action, Drame, Science-Fiction…) |
| **Année** | Filtrer par année de sortie |
| **Résolution** | 4K, 1080p, 720p, SD |
| **Codec vidéo** | x264, x265, XviD… |
| **Codec audio** | AAC, AC3, DTS, DTS-HD… |
| **Tri** | Par titre, année, note, résolution, codec vidéo ou audio |
| **Ordre** | Croissant ou décroissant |

**Cartouches déselectionnables** — Chaque filtre actif s'affiche sous forme de cartouche avec un bouton × pour le retirer. Cela permet de visualiser et gérer facilement les critères en cours.

> ![Cartouches filtre personne](docs/screenshots/library-filter-tags.png)

**Filtrage par clic** — Depuis les fiches détaillées, un clic sur un badge technique (résolution, codec), un genre, un réalisateur ou un acteur filtre automatiquement la bibliothèque sur ce critère. Les réalisateurs et acteurs sont distingués par des icônes différentes (mégaphone pour le réalisateur, buste pour l'acteur).

**Recherche étendue** — Le mode « Titre + Synopsis » permet de chercher des mots-clés dans le synopsis des films (ex : chercher « espace » trouve les films de science-fiction même si le mot n'est pas dans le titre).

### Courts-métrages dans la bibliothèque

- **Filtre « Courts »** — Le sélecteur de type de la grille propose désormais
  Tous / Films / Séries / **Courts**. Par défaut (Tous) et sous « Films », les
  courts-métrages (`is_short`) sont masqués ; ils n'apparaissent que via le
  type « Courts ».
- **Ranger des courts en collection (sélection en masse)** — Activer le mode
  « Suppression » (qui est en réalité un mode sélection), cocher plusieurs
  jaquettes, puis cliquer **« Ajouter à une collection »**. Saisir un nom de
  collection (un nom existant est réutilisé, un nouveau nom la crée). Les courts
  sélectionnés sont rattachés à la collection locale et leurs symlinks sont
  déplacés vers `video/Films/Courts/{collection}/`. Action réservée à la machine
  maître (modification de la base et des symlinks).

### Fiches détaillées

> ![Fiche détaillée film](docs/screenshots/movie-detail.png)

Chaque film dispose d'une fiche complète affichant :

- **Jaquette** zoomable — clic pour agrandir en plein écran (lightbox)
- **Notes** — badges colorés IMDb (jaune) et TMDB (vert/orange/rouge selon le score)
- **Liens externes** — accès direct vers les fiches IMDb et TMDB
- **Genres** — sous forme de tags cliquables
- **Badges techniques** — résolution (bleu), codec vidéo et audio (violet), langues (vert). Chaque badge est cliquable pour filtrer toute la bibliothèque sur ce critère
- **Crédits** — réalisateur et acteurs sous forme de liens. Un clic affiche tous les films de cette personne dans la bibliothèque
- **Synopsis** complet
- **Bouton Visionner** — lance la lecture via mpv
- **Bouton Corriger** — ré-association TMDB (voir section dédiée)
- **Informations fichier** — panneau dépliable avec chemin storage, chemin symlink, codec, résolution, taille du fichier et IDs externes (TMDB, IMDb)

> ![Fiche détaillée série](docs/screenshots/series-detail.png)

Pour les **séries**, la fiche affiche en plus :

- Le nombre de **saisons** et d'**épisodes**
- Les **badges techniques agrégés** à partir de l'ensemble des épisodes (valeurs distinctes)
- La **liste des saisons** sous forme de panneaux dépliables, chaque épisode ayant :
  - Son numéro (E01, E02…) et son titre
  - Un bouton **lecture** (triangle play) pour lancer l'épisode dans mpv
  - Un bouton **fichier** pour afficher le chemin du fichier

### Correction des associations TMDB

> ![Overlay de ré-association](docs/screenshots/reassociate.png)

Lorsqu'un film ou une série est mal identifié par TMDB, le bouton **Corriger** ouvre un overlay de ré-association :

1. **Recherche** — Saisir le titre correct dans le champ de recherche
2. **Résultats** — Les candidats TMDB s'affichent avec :
   - Jaquette miniature
   - Titre et année
   - Score de correspondance (badge vert/orange/rouge)
   - Popularité TMDB
   - Synopsis abrégé
3. **Sélection** — Cliquer sur « Sélectionner » pour remplacer l'association TMDB
4. Les métadonnées (titre, synopsis, genres, note TMDB **et note IMDb**, jaquette) sont automatiquement mises à jour

> **Rafraîchir une association déjà correcte** — La carte marquée « Association actuelle » expose un bouton **Rafraîchir les données** : il relance l'enrichissement sur le même `tmdb_id` (note TMDB, `imdb_id` et note IMDb du cache local) sans changer l'association. Utile quand un film/série correctement associé n'a pas de note — typiquement importé avant que l'enrichissement des notes n'existe.

### Lecteur vidéo intégré

Le bouton **Visionner** (films) ou le bouton **play** (épisodes) lance la lecture du fichier via le lecteur configuré. Un indicateur de statut s'affiche pendant la lecture.

**Trois modes de lecture** sont disponibles via les profils lecteur (`/config` > Lecteur) :

| Mode | Target | Description |
|------|--------|-------------|
| **Local** | `local` | Lance le lecteur directement sur la machine serveur |
| **SSH Linux** | `remote` | Lance le lecteur sur une machine Linux distante via SSH (ex: `env DISPLAY=:0 mpv`) |
| **SSH Windows** | `remote` | Envoie le chemin à un watcher sur une machine Windows via SCP |

#### Configuration d'un poste Windows distant

Pour lancer des films/séries sur un PC Windows depuis CineOrg (serveur Linux), plusieurs étapes sont nécessaires :

**1. Installer OpenSSH Server sur Windows**

```
Paramètres > Applications > Fonctionnalités facultatives > Ajouter une fonctionnalité > OpenSSH Server
```

Puis dans PowerShell (admin) :

```powershell
Start-Service sshd
Set-Service -Name sshd -StartupType Automatic
```

**2. Configurer l'authentification par clé SSH**

Sur le serveur Linux, copier la clé publique. Pour un compte administrateur Windows, la clé doit être dans `C:\ProgramData\ssh\administrators_authorized_keys` (et non `~/.ssh/authorized_keys`) :

```bash
# Depuis Linux, afficher la clé publique
cat ~/.ssh/id_ed25519.pub
```

Sur Windows (PowerShell admin), créer le fichier et fixer les permissions :

```powershell
# Coller la clé publique dans le fichier
Set-Content -Path "C:\ProgramData\ssh\administrators_authorized_keys" -Value "ssh-ed25519 AAAA... user@host"

# Fixer les permissions (obligatoire)
icacls "C:\ProgramData\ssh\administrators_authorized_keys" /inheritance:r /grant "SYSTEM:F" /grant "Administrators:F"
```

Vérifier la connexion depuis Linux :

```bash
ssh Utilisateur@192.168.1.XX "echo OK"
```

**3. Installer mpv sur Windows**

Télécharger mpv depuis https://mpv.io/installation/ et extraire dans `C:\Apps\mpv\`.

Ajouter `C:\Apps\mpv` au PATH Windows (Paramètres > Variables d'environnement).

**4. Accès au NAS via chemin UNC**

Les lecteurs réseau mappés (ex: `N:`) ne sont pas visibles dans les sessions SSH. Il faut utiliser un chemin UNC avec authentification guest :

```powershell
net use \\192.168.1.XX\partage "" /user:guest
```

**5. Installer le watcher mpv**

Le fichier `mpv_watcher.ps1` (inclus dans le dépôt) surveille un fichier queue et lance mpv dans la session interactive du bureau. SSH ne peut pas lancer directement une application GUI sur le bureau Windows.

Copier le fichier sur Windows :

```bash
scp mpv_watcher.ps1 Utilisateur@192.168.1.XX:C:/Apps/mpv_watcher.ps1
```

Configurer le démarrage automatique (PowerShell sur Windows) :

```powershell
$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut("$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\mpv_watcher.lnk")
$Shortcut.TargetPath = "powershell.exe"
$Shortcut.Arguments = "-ExecutionPolicy Bypass -WindowStyle Hidden -File C:\Apps\mpv_watcher.ps1"
$Shortcut.Save()
```

Le watcher se lancera automatiquement à chaque connexion de l'utilisateur.

**6. Configurer le profil dans CineOrg**

Dans la page Configuration (`/config` > Lecteur), créer un profil avec :

| Paramètre | Valeur |
|-----------|--------|
| Commande | `mpv` |
| Cible | `remote` |
| Hôte SSH | `192.168.1.XX` (IP du PC Windows) |
| Utilisateur SSH | Nom d'utilisateur Windows |
| Préfixe local | Chemin côté serveur (ex: `/media/NAS64`) |
| Préfixe distant | Chemin UNC (ex: `\\192.168.1.XX\partage`) |

> **Fonctionnement** : CineOrg envoie le chemin du fichier via SCP (pour préserver l'encodage UTF-8 des caractères accentués) dans `C:\Apps\mpv_queue.txt`. Le watcher détecte le fichier et lance mpv dans la session de bureau.

### Traitement et validation

> ![Page de traitement](docs/screenshots/workflow.png)

La page **Traitement** (`/workflow`) permet de lancer le pipeline de traitement des nouveaux fichiers directement depuis le navigateur :

1. **Scan** des répertoires de téléchargement
2. **Identification** via TMDB/TVDB avec scoring de correspondance
3. **Validation automatique** pour les résultats à haute confiance (score >= 85%)

La progression s'affiche en temps réel via SSE (Server-Sent Events).

> ![Page de validation](docs/screenshots/validation.png)

La page **Validation** (`/validation`) liste les fichiers en attente de validation manuelle. Pour chaque fichier :

- Affichage du nom original et des candidats TMDB/TVDB proposés
- Possibilité de **valider** un candidat, de le **rejeter** ou de **rechercher** manuellement un titre alternatif
- Recherche par titre ou par ID TMDB/TVDB direct

### Transfert

> ![Page de transfert](docs/screenshots/transfer.png)

La page **Transfert** (`/transfer`) gère le déplacement des fichiers validés vers le stockage organisé :

- Renommage selon le format standardisé.
- Création de la structure de répertoires (genre/lettre/subdivision pour les films, lettre/titre/saison pour les séries).
- Création des symlinks dans `video/`.
- Création des hardlinks de seeding dans `downloads/`.
- Gestion des **conflits** (doublons détectés) via dialogue overlay avec cascade série et aide à la décision par scoring qualité.

La progression s'affiche en temps réel via SSE (préparation du batch et exécution du transfert).

### Qualité et doublons

- **Page Qualité** (`/quality`) — classe les films et épisodes selon le score qualité (résolution + codecs + bitrates). Permet d'identifier les candidats à l'upgrade (versions HD ou HDR disponibles).
- **Page Doublons** (`/duplicates`) — liste les doublons de la base (même film référencé deux fois) et les doublons physiques détectés via hash SHA-256.

### Corbeille

La **corbeille** (`/library/trash`) est une poubelle réversible : les fichiers supprimés depuis la bibliothèque y sont envoyés avec leurs métadonnées sérialisées. Possibilité de restaurer ou de vider définitivement.

La suppression est restreinte à **localhost** — le bouton est masqué depuis une machine distante, et la route DELETE retourne 403. Évite les suppressions accidentelles depuis un client non supervisé.

### Maintenance

> ![Page de maintenance](docs/screenshots/maintenance.png)

La page **Maintenance** (`/maintenance`) fournit deux diagnostics et la gestion du sandbox :

- **Vérification d'intégrité** — Détecte les symlinks cassés, les fichiers storage orphelins, les entrées DB sans fichier correspondant.
- **Analyse de nettoyage** — Détecte les symlinks cassés dans `video/`, les répertoires vides, les symlinks mal placés (mauvais genre, mauvaise subdivision), les problèmes de case.
- **Sandbox** — Liste tous les fichiers sandboxés avec leur catégorie (badge : *Orphelin*, *Ancienne version*, *Doublon rejeté*, *Autre*), un indicateur de présence dans la vidéothèque (vert = une version est conservée en bibliothèque ; orange = aucune copie trouvée, fichier potentiellement unique), et un filtre par catégorie.

> **Limitation de l'indicateur « version conservée »** : cet indicateur repose sur l'extraction du titre et de l'année depuis le nom de fichier (pattern `Titre (AAAA)`). Pour des noms de release bruts ne contenant pas ce pattern (ex. noms pointés type `Octobre.2021.S01E01.x265.mkv`), l'indicateur peut afficher *orange* par prudence même si une copie existe dans la vidéothèque — c'est une dégradation sûre (jamais de fausse confirmation verte).

La **suppression définitive** (overlay sécurisé) affiche un récapitulatif du nombre de fichiers, de la taille libérée et des noms concernés, avec un avertissement explicite si un fichier semble unique (aucune version dans la vidéothèque). La suppression et la réinjection sont restreintes à la **machine maître** (localhost).

Chaque diagnostic s'exécute avec une barre de progression en temps réel (SSE) et affiche un rapport détaillé avec compteurs. Les actions correctives restent disponibles via le CLI (`uv run cineorg cleanup --fix`).

### Configuration web

> ![Page de configuration](docs/screenshots/config.png)

La page **Configuration** (`/config`) permet de visualiser et modifier les paramètres de l'application :

| Section | Paramètres |
|---------|-----------|
| **Répertoires** | Téléchargements, Stockage, Vidéo |
| **Base de données** | URL SQLite (lecture seule) |
| **Clés API** | TMDB, TVDB (masquées) |
| **Traitement** | Taille minimale fichier, seuil de score, max fichiers par sous-dossier |
| **Logging** | Niveau de log, fichier de log, rotation |

Les modifications sont enregistrées dans le fichier `.env` et prises en compte au redémarrage du serveur.

## Stack technique

- **Python 3.11+**
- **Typer + Rich** - Interface CLI interactive avec panneaux colorés
- **SQLModel** - ORM (SQLite)
- **dependency-injector** - Injection de dépendances
- **guessit** - Parsing des noms de fichiers
- **pymediainfo** - Extraction métadonnées techniques (codecs, résolution, durée)
- **httpx** - Client HTTP async pour les APIs
- **diskcache** - Cache persistant des résultats API
- **tenacity** - Retry avec backoff exponentiel
- **rapidfuzz** - Scoring de similarité des titres

## Architecture du code

Le projet suit une **architecture hexagonale** (ports & adapters) :

```
src/
├── core/                    # Domaine métier (entities, ports, value_objects)
├── adapters/                # Adaptateurs (api, cli, parsing, imdb, file_system)
├── services/                # Logique métier (workflow, repair, cleanup, matcher, …)
├── infrastructure/          # Persistance (SQLModel, repositories, hash)
├── web/                     # FastAPI + Jinja2 + HTMX
└── utils/                   # Constantes et helpers
```

Câblage centralisé dans `src/container.py` via `dependency-injector` (Singleton pour les composants stateless, Factory pour les sessions/services stateful). Persistance SQLite avec `NullPool` (évite l'épuisement des connexions avec les Factory).

> 📖 Architecture détaillée (couches, DI, persistance, pipeline, CLI, web, décisions structurantes) : [docs/architecture.md](docs/architecture.md).

## Dépannage

### Warning "Ignoring unsupported Python request"

Si vous voyez ce warning au lancement :
```
warning: Ignoring unsupported Python request `system` in version file
```

Le fichier `.python-version` contient une valeur non supportée par `uv`. Remplacez `system` par la version Python réelle :

```bash
echo "3.13" > .python-version
```

### "No module named..."

```bash
uv sync  # Réinstaller les dépendances
```

### Les fichiers ne sont pas détectés

- Vérifier que `CINEORG_DOWNLOADS_DIR` pointe vers le bon répertoire
- Vérifier que les sous-dossiers `Films/` et `Series/` existent
- Vérifier que les fichiers font plus de 100 MB (ou ajuster `CINEORG_MIN_FILE_SIZE_MB`)

### Pas de résultats API

- Vérifier que les clés API sont définies dans `.env`
- Tester avec `uv run cineorg info` (affiche si les APIs sont activées)

### Symlinks cassés après déplacement

```bash
# Nettoyage complet (symlinks cassés + mal placés + répertoires vides)
uv run cineorg cleanup --fix

# Ou réparation ciblée des symlinks uniquement
uv run cineorg repair-links --auto

# Forcer la reconstruction de l'index de recherche
rm ~/.cineorg/file_index.json
uv run cineorg repair-links --auto
```

### Base de données corrompue

```bash
# Sauvegarder et recréer
mv cineorg.db cineorg.db.backup
uv run cineorg import  # Réimporter la vidéothèque
```

### Un doublon rejeté est re-proposé à chaque traitement

Si vous choisissez « Garder l'ancien » lors de la détection de doublons, le nouveau fichier est automatiquement déplacé dans `.sandbox/rejets_doublons/`. Il ne sera plus détecté par le scanner lors des traitements suivants.

Si vous observez malgré tout ce comportement avec d'anciennes versions de l'application, déplacez manuellement le fichier concerné dans le répertoire `.sandbox/rejets_doublons/` ou supprimez-le.

### Fichier classé dans le mauvais genre

Le genre est déterminé par la **hiérarchie de priorité**. Si un film "Action/Drame" est dans "Action" au lieu de "Drame", c'est le comportement attendu (Action a une priorité plus élevée).

Si les genres ont été corrigés en base mais que le symlink est resté dans l'ancien répertoire :

```bash
# Détecter et corriger les symlinks mal placés
uv run cineorg cleanup --fix
```

## Licence

MIT
