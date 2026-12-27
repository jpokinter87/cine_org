# CineOrg

Application de gestion de vidéothèque personnelle. Scanne les téléchargements, identifie les contenus via TMDB/TVDB, renomme et organise les fichiers selon un format standardisé, et crée des symlinks pour le mediacenter.

> 📖 **Documentation détaillée** dans [`docs/`](docs/) :
> - [docs/architecture.md](docs/architecture.md) — Architecture hexagonale, DI, persistance, pipeline
> - [docs/association.md](docs/association.md) — Pipeline d'association et de réassociation TMDB/TVDB
> - [docs/hardlinks.md](docs/hardlinks.md) — Seeding via hardlinks et purge

## Table des matières

- [Installation](#installation)
- [Configuration](#configuration)
- [Architecture](#architecture)
  - [Modèle de stockage dual](#modèle-de-stockage-dual)
  - [Organisation des films](#organisation-des-films)
  - [Organisation des séries](#organisation-des-séries)
  - [Subdivision alphabétique](#subdivision-alphabétique)
- [Workflow de traitement](#workflow-de-traitement)
  - [Garde-fou des téléchargements inachevés](#garde-fou-des-téléchargements-inachevés)
  - [Zone de staging](#zone-de-staging)
  - [Validation automatique et manuelle](#validation-automatique-et-manuelle)
    - [Garde-fou de numérotation : arcs livrés en cours séparés](#garde-fou-de-numérotation--arcs-livrés-en-cours-séparés)
    - [Épisode livré en plusieurs parties : fusion et renumérotation](#épisode-livré-en-plusieurs-parties--fusion-et-renumérotation)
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
  - [Ré-association des fiches sans fichier](#ré-association-des-fiches-sans-fichier)
  - [Consolidation des fichiers externes](#consolidation-des-fichiers-externes)
  - [Migration depuis anciens NAS](#migration-depuis-anciens-nas)
  - [Purge des hardlinks](#purge-des-hardlinks)
  - [Films multi-parties](#films-multi-parties)
  - [Films en plusieurs versions](#films-en-plusieurs-versions)
  - [Surveillance de complétude des séries](#surveillance-de-complétude-des-séries)
- [Intégration Jellyfin](#intégration-jellyfin)
  - [Synchronisation Jellyfin](#synchronisation-jellyfin)
  - [Brancher Jellyfin](#brancher-jellyfin)
- [Format de nommage](#format-de-nommage)
- [Interface web](#interface-web)
  - [Lancement du serveur](#lancement-du-serveur)
  - [Tableau de bord](#tableau-de-bord)
  - [Bibliothèque](#bibliothèque)
  - [Filtres et recherche](#filtres-et-recherche)
  - [Fiches détaillées](#fiches-détaillées)
  - [Correction des associations TMDB](#correction-des-associations-tmdb)
  - [Lecteur vidéo intégré](#lecteur-vidéo-intégré)
  - [Utilisation sur téléphone](#utilisation-sur-téléphone)
  - [Accessibilité](#accessibilité)
  - [Thèmes](#thèmes)
  - [Import](#import)
  - [Qualité et doublons](#qualité-et-doublons)
  - [Corbeille](#corbeille)
  - [Fusion de fiches séries dupliquées](#fusion-de-fiches-séries-dupliquées)
  - [Maintenance](#maintenance)
  - [Configuration](#configuration-web)
- [Stack technique](#stack-technique)
- [Versioning & releases](#versioning--releases)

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

# TVDB (API v4 — les clés v3 sont refusées) : https://thetvdb.com/api-information
CINEORG_TVDB_API_KEY=votre_cle_tvdb_v4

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
| `CINEORG_IMDB_CACHE_PATH` | `imdb_cache.db` | Base SQLite dédiée au cache IMDb (`imdb_ratings` + `imdb_akas` FR/EN) |
| `CINEORG_VIEWER_PROFILES` | `JP,Patricia,Willow` | Profils spectateurs légers du foyer (séparés par des virgules ; le 1er est le profil par défaut) |
| `CINEORG_TMDB_API_KEY` | (vide) | Clé API TMDB pour les films |
| `CINEORG_TVDB_API_KEY` | (vide) | Clé API TVDB v4 pour les séries (format UUID, voir [TVDB](#tvdb-séries)) |
| `CINEORG_MIN_FILE_SIZE_MB` | `100` | Taille minimum en MB |
| `CINEORG_MATCH_SCORE_THRESHOLD` | `85` | Seuil de validation auto (%) |
| `CINEORG_MAX_FILES_PER_SUBDIR` | `50` | Max fichiers par sous-dossier |
| `CINEORG_HARDLINK_RETENTION_DAYS` | `90` | TTL des hardlinks de seeding (jours) |
| `CINEORG_DELUGE_HOST` / `CINEORG_DELUGE_PORT` | `127.0.0.1` / `58846` | Démon Deluge (port RPC local, pas le port de forwarding VPN) |
| `CINEORG_DELUGE_USERNAME` / `CINEORG_DELUGE_PASSWORD` | (vide) | Identifiants RPC Deluge (`~/.config/deluge/auth`) ; active le retrait des torrents à la purge et le contrôle des téléchargements inachevés au scan |
| `CINEORG_SANDBOX_DIR` | `{storage}/.sandbox` | Sandbox orphelins (même volume que storage) |
| `CINEORG_JELLYFIN_DIR` | `/media/Serveur/JellyfinLib` | Répertoire de l'arbre Jellyfin (symlinks + NFO) |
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

#### Ancien dossier sans année

Les nouveaux épisodes sont toujours rangés dans `Titre (Année)`. Si une série déjà présente
a encore des liens dans un ancien dossier `Titre`, ils sont reversés dans `Titre (Année)`
juste après le transfert (écran Import et commande `process`), et l'ancien dossier est retiré
s'il est vide. Seuls les liens de `video/` bougent, jamais les fichiers de `storage/`.
Seuls les épisodes de la même fiche sont déplacés : deux séries homonymes ne sont pas
mélangées, et un lien déjà présent n'est jamais écrasé.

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
         Garde-fou : téléchargement terminé ? (Deluge, sinon sondage)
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

### Garde-fou des téléchargements inachevés

Un fichier en cours de téléchargement a déjà sa taille finale (préallocation du client
BitTorrent) mais son contenu est encore en grande partie à zéro. Le transférer rangerait un
fichier vide dans la bibliothèque. Avant toute analyse, le scan vérifie donc chaque nouveau
fichier :

- **Deluge fait foi** (si `CINEORG_DELUGE_USERNAME`/`PASSWORD` sont renseignés) : un fichier
  dont la progression dans son torrent est inférieure à 100 % est écarté (une seule requête
  RPC par scan).
- **Sinon, sondage du contenu** (fichier hors torrent, Deluge injoignable ou non configuré) :
  64 blocs de 64 Kio répartis dans le fichier sont lus ; il est écarté si plus de 5 % sont
  entièrement nuls, ou si un `.mkv` n'a pas d'en-tête Matroska.

Les fichiers écartés ne sont ni supprimés ni marqués : ils figurent dans les résultats
(« En cours de téléchargement », avec le motif, par ex. « Deluge : 63 % » ou « 41 % de
blocs vides ») et sont repris automatiquement au scan suivant, une fois complets.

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
| Plusieurs candidats, meilleur score ≥ 95 % **ET** écart ≥ 2 points avec le suivant | Auto-validation (haute confiance) |
| Plusieurs candidats ex æquo (écart < 2 points) | Validation manuelle (**homonymes**) |
| Plusieurs candidats au-dessus du seuil | Validation manuelle (ambiguïté) |
| Aucun candidat / score < 85 % | Validation manuelle |

#### Garde-fous contre les séries homonymes

Le score des séries repose uniquement sur la similarité du titre : deux fiches homonymes
(par exemple *The Killing* danoise de 2007 et sa reprise américaine de 2011) obtiennent le
même score, et seul l'ordre de retour de l'API — c'est-à-dire la popularité — les
départagerait. Quatre protections évitent qu'une série soit rattachée à la mauvaise fiche,
ou pire, éclatée sur les deux :

1. **Refus de l'ex æquo** : si le deuxième candidat est à moins de 2 points du premier,
   aucune auto-validation n'a lieu — le choix revient à l'utilisateur.
2. **Cohérence du lot** : les fichiers sont regroupés par titre extrait du nom de fichier.
   Si, au sein d'un groupe, les candidats retenus ne désignent pas tous la même fiche,
   *tout le groupe* part en validation manuelle. Ce cas survient quand une saison est plus
   longue que le canon de la fiche retenue : le filtrage par nombre d'épisodes élimine cette
   fiche pour les derniers épisodes, qui basculeraient alors sur la fiche homonyme.
3. **Alignement de l'année** : quand le nom de fichier porte une année, les candidats dont
   l'année de première diffusion s'en écarte de plus d'un an sont écartés. Deux précautions
   encadrent ce filtre : un candidat sans année connue n'est jamais écarté (année inconnue
   n'est pas année divergente), et si *aucun* candidat n'est aligné — année du nom de fichier
   erronée, fréquent sur les releases — la liste d'origine est conservée intégralement et
   l'arbitrage revient à l'utilisateur.
4. **Année dans le titre** : *Paris Police 1905* et *Paris Police 1900* se ressemblent à 94 %.
   Quand les deux titres portent des années différentes, le score est plafonné à 50 % : sans la
   bonne fiche parmi les candidats, le choix revient à l'utilisateur.

Une fois le bon candidat validé une seule fois, la cascade série propage le choix à tous les
autres épisodes du lot.

#### Vérification par le générique

Quand plusieurs candidats portent le même titre, le générique dit lequel est le bon.

**Dans l'écran Import**, le bouton « Vérifier par le générique » d'un fichier à arbitrer lance la
lecture. Le candidat désigné passe en tête avec un badge (« Générique : © 1978 ») et les preuves
s'affichent au-dessus ; « Choisir » reste à cliquer. Un autre fichier peut être arbitré pendant la
lecture. Une seule lecture à la fois, jamais pendant un scan, un rangement ou une fusion. Le
résultat est gardé jusqu'au redémarrage du serveur.

**Dans le terminal** (`uv run cineorg validate manual`), l'option `a` lit le générique et
recommande le candidat qu'il désigne, par l'année du copyright ou par le casting :

```
  King Kong (2005) : 14 nom(s) sur 16 (Naomi Watts, Jack Black, Adrien Brody, …)
  King Kong (1933) : 4 nom(s) sur 15 (Fay Wray, Robert Armstrong, …)

Le générique désigne King Kong (2005). Valider ? [y/n] (y)
```

**Rien n'est validé sans votre confirmation**, et la vidéo n'est que lue.

**Films : l'année d'abord.** La dernière minute affiche souvent « © 1978 » (chiffres romains
compris). L'année la plus récente est retenue, car chansons et archives en affichent de plus
anciennes. Si elle correspond, à un an près, à un seul des candidats et que le titre concorde avec
celui du fichier, la lecture s'arrête là. Pour une série, l'année n'est pas utilisée : c'est celle
de l'épisode.

**Sinon, le casting.** Un candidat est recommandé s'il a au moins **2 noms propres** (absents du casting des autres
candidats) et **2 d'avance** sur chaque rival. Un nom de famille seul ne compte pas. Tant que la
preuve n'est pas forte, la lecture enchaîne :

1. **Le générique de début.** Une sonde rapide parcourt les 12 premières minutes à la recherche de
   mentions comme « Directed by » ou « Réalisé par ». Si elle en trouve, cet endroit est lu image par
   image, chaque seconde ; sinon, la lecture passe directement à la fin.
2. **Le générique de fin**, sur les 5 dernières minutes. Si des crédits de doublage le suivent
   (« Version française », « Deutsche Fassung »…), la fin réelle, juste avant eux, est relue de près.
3. **Pour un film**, jusqu'à 12 minutes avant la fin. **Pour une série**, deux autres épisodes de la
   même saison, dans le même dossier.

Sans conclusion, le motif est affiché et le choix reste manuel :

| Motif | Explication |
|-------|-------------|
| « aucun texte lisible », « aucun nom des castings retrouvé » | Générique coupé, stylisé, en écriture non latine, ou film d'animation dont seules les voix françaises sont créditées |
| « un seul nom retrouvé » | Peut être une coïncidence |
| « le générique ne départage pas », « noms communs à plusieurs candidats » | Castings trop proches |
| « casting indisponible pour un candidat aussi bien noté » | Ce candidat pourrait partager les noms trouvés |
| « l'année et le casting (…) se contredisent » | Les deux indices désignent des candidats différents |
| « lecture interrompue » | 90 secondes par fichier dépassées |

Prérequis : `sudo apt install ffmpeg tesseract-ocr tesseract-ocr-fra`.

#### Garde-fou de type : un épisode ne peut pas devenir un film

Le type d'un média se décide sur **le fichier**, jamais sur la seule source de l'API. La
source `tmdb_tv` est ambiguë : elle désigne une série TMDB, mais sert aussi aux *films*
classés en série sur TMDB, pour lesquels la fiche film est le bon rangement.

Quand le nom de fichier porte formellement une saison **et** un épisode, un candidat
`tmdb_tv` est donc traité comme une série : son `tvdb_id` est résolu pour que tout l'aval
(épisodes, complétude, symlinks) reste sur TVDB par identifiant. Si la série n'existe pas
sur TVDB, le fichier est **ignoré avec un message explicite** plutôt que rangé en film —
une fiche film créée à partir d'un épisode est difficile à rattraper.

#### Garde-fou de numérotation : arcs livrés en cours séparés

Les teams de release découpent les longs arcs d'anime en cours numérotés `S01`, `S02`,
`S03`, alors que TMDB et TVDB rangent l'arc entier dans **une seule saison de la série
mère**, à numérotation continue. *Bleach: Thousand-Year Blood War* est ainsi la saison 17
de *BLEACH* chez TVDB (épisodes 1 à 50), et la saison 2 chez TMDB — aucun des deux
fournisseurs n'a de fiche distincte pour l'arc, alors qu'IMDb en publie une
(`tt14986406`). Sans réalignement, `S02E05` hérite du titre de l'épisode 5 de la saison 2
de la série de 2004.

CineOrg détecte le décalage en croisant deux signaux vérifiables :

1. **le nom de la saison chez le fournisseur** — traduit en anglais, langue de nommage des
   releases — apparaît dans le nom de fichier en plus du titre de la série
   (« Bleach: Thousand-Year Blood War ») ;
2. **les cours d'une même saison sont séparés par plusieurs mois de diffusion** : regrouper
   les épisodes sur un écart de plus de 90 jours redonne le découpage des releases
   (13 + 13 + 14 épisodes pour les trois premiers cours de TYBW).

Le cours *N* du nom de fichier est alors mappé sur le *N*-ième groupe, et le numéro
d'épisode décalé en conséquence (`S02E05` → `S17E18`).

**La détection ne s'applique jamais seule.** Un fichier reconnu est **exclu de
l'auto-validation** et part en validation manuelle avec la proposition affichée :

```
1 fichier(s) laissé(s) en validation manuelle : numérotation décalée par rapport au canon
  ↻ cour 2 de « Bleach: Thousand-Year Blood War » → S17E18 (au lieu de S02E05)
```

Le réalignement est appliqué au moment du transfert, une fois la fiche confirmée. Toute
incertitude — aucun nom de saison reconnu, cours absent, dates de diffusion manquantes,
API indisponible — annule la proposition : le fichier garde sa numérotation d'origine et
reste en validation manuelle, plutôt que d'être renuméroté à tort.

#### Épisode livré en plusieurs parties : fusion et renumérotation

Certaines releases coupent un pilote ou un final double en deux fichiers. La saison compte
alors plus de fichiers que TVDB n'a d'épisodes et **tous les numéros suivants sont décalés**.
Exemple : *Defiance* S01, 13 fichiers pour 12 épisodes, le pilote de 85 min étant livré en
E01 (47 min) + E02 (43 min).

Au scan, toute saison ayant plus de fichiers que d'épisodes TVDB est tenue à l'écart de la
validation automatique, depuis l'écran Import comme avec `process`. CineOrg cherche ensuite
quels fichiers consécutifs réunir pour retrouver les durées officielles (écart admis : 12 %,
4 min au minimum, sans dépasser le quart de la durée pour un épisode très court). Les épisodes
spéciaux (saison 0) ne sont pas redécoupés. Une saison validée à la main est contrôlée aussi. Si **une seule** solution existe, l'écran Import montre la correspondance
complète dans « Cas particuliers » avec le bouton **Fusionner et renuméroter** :

1. les parties sont réunies sans réencodage (`ffmpeg`), puis le résultat est contrôlé (durée,
   pistes, image et décodage à la jointure) ; en cas d'échec, rien ne change ;
2. la saison passe en « Prêts » avec les bons numéros et titres : il reste à la ranger.

Seules les pistes présentes dans toutes les parties sont conservées ; les autres sont
annoncées avant le clic. Les polices jointes aux sous-titres sont gardées. Les parties d'origine restent en place pour le partage et sont
purgées comme les autres fichiers, une fois le fichier fusionné rangé.

| Raison affichée | Que faire |
|---|---|
| « une partie de la saison est déjà rangée » | Remettre l'épisode rangé en attente, puis rescanner |
| « la numérotation a un trou ou un doublon », « un fichier de la saison n'est pas dans la file » | Attendre la fin du téléchargement, puis rescanner |
| « aucun regroupement… », « plusieurs regroupements… », « TVDB ne donne pas toutes les durées » | Arbitrer à la main ou accepter le découpage alternatif |
| « les parties n'ont pas les mêmes pistes vidéo ou audio » | Fusion sans réencodage impossible |

Prérequis : `ffmpeg` et `ffprobe`. Prévoir l'espace d'une copie de l'épisode fusionné.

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
Score = 100% × titre
        (puis filtrage par année alignée et par nombre d'épisodes compatible)
```

#### Matching bilingue

Pour les films, le système compare le titre recherché avec **le titre localisé ET le titre original**, gardant le meilleur score. Cela gère les cas comme :
- Recherche "Kill Bill" → Candidat "Kill Bill Vol. 1" (japonais : "キル・ビル")

### Détection des doublons

La détection des doublons est effectuée **avant** le transfert. Un dialogue overlay dans le résumé batch propose une décision pour chaque conflit, avec cascade par série.

**Critères de détection** :

- Titre normalisé (articles Le/La/The/A ignorés, accents retirés, ponctuation).
- Année : deux années connues et distantes de plus d'un an désignent des œuvres différentes (*Dark Matter* 2015 et 2024) et ne sont pas des doublons. Un an d'écart ou une année absente reste à trancher.
- Tous les dossiers de même titre sont examinés : si une série est répartie entre « Titre » et « Titre (Année) », chaque épisode est comparé au dossier qui le contient.
- Pour les séries : saison + épisode déjà présents (les saisons partielles sont respectées) ; chaque épisode est comparé au fichier du même épisode, et une plage `S01E01-E03` compte pour trois.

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

- `keep_new` — remplacer l'existant par le nouveau fichier.
- `keep_old` — skip le nouveau (reste en `downloads/`).
- `keep_old + corbeille` — skip le nouveau **et** déplacer la source dans `.trash/` (évite qu'elle soit re-détectée à chaque workflow ; le dossier parent vidé est nettoyé).
- `keep_both` (« Garder les deux ») — **film** : l'existant reste en place et le nouveau fichier devient une **version supplémentaire** de la même fiche (voir [Films en plusieurs versions](#films-en-plusieurs-versions)). **Série** : l'existant est isolé dans `.sandbox/`. Si le nom est déjà pris, le nouveau fichier reçoit un suffixe « (2) », « (3) »… : rien n'est écrasé.
- `sandbox` — déplacer le nouveau dans `.sandbox/` pour décision ultérieure.

Le bouton de transfert reste **grisé** tant que tous les conflits ne sont pas tranchés.

### Hardlinks et seeding

Pour préserver le seeding BitTorrent après transfert, CineOrg crée un **hardlink** dans `downloads/` pointant vers le nouveau fichier dans `storage/`. Le client torrent voit toujours le fichier à son chemin d'origine, sans doubler l'occupation disque.

- **TTL configurable** via `CINEORG_HARDLINK_RETENTION_DAYS` (défaut : 90 jours).
- **Intégration Deluge** (si `CINEORG_DELUGE_USERNAME`/`PASSWORD` sont renseignés) : à expiration, le torrent est **retiré de Deluge avec ses données** au lieu d'effacer le seul lien — sinon Deluge passe le torrent en erreur et, à la « Vérification », re-télécharge le fichier, qui revient alors à chaque traitement.
- **Cross-device** géré : si `downloads/` et `storage/` sont sur des volumes différents, la création échoue silencieusement sans interrompre le transfert.
- **Purge quotidienne** via un timer systemd (fichiers dans `deploy/`).
- **Re-scan évité** : le scanner ignore les fichiers avec `st_nlink > 1`.

> 📖 Installation du timer et détails : [docs/hardlinks.md](docs/hardlinks.md).

### Sandbox

Le répertoire `.sandbox/` (sur le même volume que `storage/`, pour éviter les copies réseau) recueille deux familles de fichiers :

- les **orphelins** (fichiers physiques sans symlink les référençant), isolés sous `.sandbox/orphans/` ;
- les **anciennes versions** écartées par un transfert lorsqu'un fichier de meilleure qualité les remplace ; elles reproduisent l'arborescence de `storage/` à la racine de la sandbox.

Le déplacement est non destructif dans les deux cas, et la réinjection dans le workflow (scan → match → transfer) reste possible.

#### Purge vérifiée

La sandbox grossit à chaque remplacement et doit être purgée périodiquement. Comme elle contient parfois la **seule copie** d'un média, chaque fichier est confronté à la vidéothèque avant toute suppression : on cherche en base la fiche correspondante (série + saison + épisode, ou film + année) et l'on vérifie que son fichier est **physiquement présent hors sandbox**. Trois statuts en découlent :

| Statut | Signification | Suppression |
|---|---|---|
| **Remplacé** | Une version vit dans la vidéothèque | Autorisée |
| **Seule copie** | Aucun remplaçant — la sandbox détient l'unique exemplaire | **Toujours refusée** |
| **À vérifier** | Impossible de trancher (nommage hors schéma, fichier non vidéo) | Refusée sauf case « Inclure les à vérifier » |

Le refus est appliqué **côté serveur**, pas seulement dans l'interface : une requête forgée à la main ne peut pas effacer un fichier protégé, et la case de forçage ne débloque jamais le statut « Seule copie ».

La page Maintenance affiche un badge par ligne, un filtre par statut et un bouton **« Sélectionner les N purgeables »** qui ne coche que les fichiers vérifiés — la purge périodique tient ainsi en deux clics. La colonne *Récupérable* distingue l'espace réellement libéré : un fichier partageant son inode avec la vidéothèque (hardlink) affiche `—`, car le supprimer ne rend aucun octet.

Les fichiers multi-épisodes (`S05E01-E06`) sont résolus via le champ `episode_end` ; à défaut de fiche couvrant la plage, ils basculent en « Seule copie » et restent protégés.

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

#### Importer les datasets IMDb (notes et titres alternatifs)

```bash
# Télécharger et importer le dataset title.ratings (~6 Mo compressé)
uv run cineorg imdb import

# Importer aussi les titres alternatifs FR/EN (title.akas.tsv.gz)
uv run cineorg imdb import --akas

# Forcer le re-téléchargement même si le fichier est récent
uv run cineorg imdb import --force
```

Les fichiers sont téléchargés dans `.cache/imdb/` et importés dans une base SQLite dédiée (`imdb_cache.db`, configurable via `CINEORG_IMDB_CACHE_PATH`), attachée automatiquement en lecture lors des recherches dans la bibliothèque. La table `imdb_akas` ne conserve que les titres français et anglais (régions `FR`/`US`/`GB` ou langues `fr`/`en`). L'import des notes ne sera refait que si le fichier a plus de 7 jours (30 jours pour `akas`).

#### Migrer les tables IMDb hors de `cineorg.db`

Si une installation existante stocke encore `imdb_ratings` et `imdb_akas` dans `cineorg.db` (plusieurs gigaoctets), vous pouvez les déplacer vers `imdb_cache.db` (en filtrant les titres alternatifs FR/EN) puis compacter `cineorg.db` :

```bash
# Simuler la migration et voir les volumes sans rien modifier
uv run cineorg imdb migrate-cache --dry-run

# Migrer vers imdb_cache.db, supprimer les tables IMDb de cineorg.db et exécuter VACUUM
uv run cineorg imdb migrate-cache

# Optionnel : copier sans supprimer les tables dans cineorg.db
uv run cineorg imdb migrate-cache --keep-source
```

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
- Vérifier les candidats [par le générique](#vérification-par-le-générique) (option `a`)
- Rechercher manuellement par titre
- Entrer un ID IMDB/TMDB/TVDB directement (pour un épisode, les ID TMDB et IMDb sont cherchés parmi les séries seulement)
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

# … et résumés d'épisodes manquants (titres existants jamais écrasés)
uv run cineorg enrich-episode-titles --overviews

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

### Ré-association des fiches sans fichier

`repair-links` part des symlinks cassés ; `relink-movies` part de l'autre bout : les **fiches films en base sans `file_path`/`symlink_path`** (import d'une vidéothèque, matching incomplet) dont le fichier existe pourtant sur le disque. Ces fiches apparaissent dans le filtre web « Sans fichier ». La commande retrouve le fichier et renseigne la base.

```bash
# Simulation (lecture seule, par défaut)
uv run cineorg relink-movies

# Appliquer les liens sûrs
uv run cineorg relink-movies --execute

# Ajuster le seuil canonique d'auto-liaison (défaut : 85)
uv run cineorg relink-movies --execute --min-score 90

# Liens sûrs PUIS revue interactive des cas litigieux (implique l'exécution)
uv run cineorg relink-movies --suggest
```

**Fonctionnement :**

1. **Tier 1 — `video/`** : si un symlink formaté existe déjà pour le titre + année, il est réutilisé tel quel (`file_path` = sa cible, `symlink_path` = le symlink).

2. **Tier 2 — `storage/`** : sinon, recherche floue du fichier physique en utilisant le **titre localisé, le titre original et les titres alternatifs (AKA)** récupérés via TMDB (utile pour les films rangés sous leur titre international, ex. « Ukryta gra » → « The Coldest Game »). Chaque candidat est scoré avec la formule canonique du workflow `process` (**titre 50 % + année 25 % + durée 25 %**) et n'est lié qu'au-dessus du seuil (85 par défaut). Un symlink au nom canonique est alors créé à la bonne destination ; le fichier physique brut n'est pas renommé (voir `rename-canonical` pour cela).

   Le **garde-fou durée** écarte automatiquement les featurettes (« making-of » bien plus court que le film) et les mauvais films de même année.

3. **Coquilles vides** : les fiches dont aucun fichier n'est trouvé restent intactes (supprimables via le bouton « fiche fantôme » de l'interface web).

**Mode `--suggest`** : après application des liens sûrs (non proposés), chaque fiche restante est présentée en interactif avec les candidats de la bande litigieuse (score 60-85). Pour chaque fiche :

- `<n>` — lier au candidat numéro *n* ;
- `v<n>` — **visionner** le candidat *n* via mpv (lecteur configuré) pour vérifier à l'écran ;
- `t` — saisir un **titre manuel** : relance la recherche storage **sans garde-fou** (classée par similarité de titre), pour les fichiers au nom corrompu (ex. un recut « Inversion intégrale » d'année différente) ;
- `Entrée` — passer ; `q` — quitter.

> ⚠️ `--suggest` implique l'exécution : les liens sûrs **et** les choix manuels sont écrits en base.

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
| `BROKEN` | Symlink brisé même après recherche dans `--alt-root`. |
| `ALREADY_ON_DESTINATION` | Cible déjà sur le nouveau NAS — rien à faire. |
| `NOT_SYMLINK` | Fichier physique trouvé dans la source — signalé. |

Le plan est écrit en JSON (versionné, désérialisable) et accompagné de trois CSV de revue (`low_rated.csv` / `unrated.csv` / `broken.csv`) listant `symlink_path`, note, source de la note, et titre matché.

**Phase apply** : pour chaque item `MIGRATE` non encore `COMMITTED` dans le state store, lance `rsync -a --partial --inplace --bwlimit=NM` avec retry sur paliers de bande passante (par défaut **25 → 20 → 15 → 10 → 5 MB/s**). Vérifie ensuite le hash xxh3_64 source/destination ; en cas de mismatch, la destination est supprimée et la source reste intacte. Si OK, le symlink est swappé via `os.symlink` + `os.replace` (atomique sur même filesystem) et l'item est marqué `COMMITTED`.

Le state store est un journal SQLite local (par défaut `<plan>.json.state.sqlite`) qui suit chaque item via les statuts `PENDING` → `COPYING` → `COPIED` → `VERIFIED` → `COMMITTED` (ou `FAILED_COPY` / `FAILED_VERIFY` / `FAILED_OTHER`). Une exécution interrompue peut être relancée : seuls les items non `COMMITTED` sont retraités, et les items dont la destination existe déjà avec le bon hash sont finalisés sans re-rsync.

**Options principales** :

- `--source PATH` : racine de scan (anciens NAS montés en lecture).
- `--output PATH` : chemin du plan JSON.
- `--csv-dir PATH` : répertoire des CSV de revue (omis = pas de CSV).
- `--alt-root PATH` (multi) : racines alternatives où retrouver les cibles brisées (utile quand un fichier physique a été déplacé sur un autre disque).
- `--threshold FLOAT` : note minimale (échelle 0-10), défaut `6.0`.
- `--state-store PATH` (apply / status) : journal SQLite custom.

**Sécurité** : `apply` n'efface jamais la source. Le réordonnancement se fait uniquement par swap des symlinks. La suppression effective de la source relève d'une étape ultérieure (post-validation), hors du périmètre de cette commande.

### Purge des hardlinks

La commande `purge-hardlinks` supprime les hardlinks de seeding expirés (TTL `CINEORG_HARDLINK_RETENTION_DAYS`, défaut 90 jours). Elle est généralement déclenchée automatiquement par un timer systemd, mais peut être lancée manuellement :

```bash
# Purger les hardlinks expirés
uv run cineorg purge-hardlinks

# Simulation (aucune modification)
uv run cineorg purge-hardlinks --dry-run

# Forcer la purge de tous les hardlinks (ignore expires_at)
uv run cineorg purge-hardlinks --force
```

Les fichiers physiques dans `storage/` ne sont **jamais** touchés.

- **Avec Deluge** : un torrent est retiré (avec ses données dans `downloads/`) seulement quand **tous** ses fichiers suivis ont expiré — un pack de saison reste en seed jusqu'à l'expiration de son dernier épisode (« Reporté »). Un torrent contenant une vidéo sans autre copie (`nlink = 1`) n'est jamais retiré (« Bloqué »). Si Deluge est injoignable, rien n'est purgé ce jour-là.
- **Sans Deluge**, ou pour un torrent déjà retiré à la main : seul le hardlink dans `downloads/` est supprimé, et les dossiers parents vides sont nettoyés ascendant jusqu'à `downloads_dir`.

**Installation du timer systemd** (purge quotidienne automatique) :

```bash
sudo cp deploy/cineorg-purge.service /etc/systemd/system/
sudo cp deploy/cineorg-purge.timer   /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cineorg-purge.timer
```

> 📖 Détails et diagnostic : [docs/hardlinks.md](docs/hardlinks.md).

### Films multi-parties

Certains films rares sont distribués en plusieurs parties indépendantes (ex. : *Nos meilleures années*, *Docteur Mabuse le joueur*). CineOrg les gère comme une **fiche unique** : lors du transfert, la Partie 1 reste attachée à la fiche film principale tandis que les parties suivantes (Partie 2, Partie 3…) sont enregistrées dans la table `movie_parts`, liées à la même fiche par leur `movie_id`.

**Dans l'interface web**, la fiche film affiche un bloc **Parties** listant chaque partie avec son nom de fichier et un bouton de lecture individuel. Le bouton **Visionner** en tête de fiche lance toujours la Partie 1.

**Au transfert**, la détection est automatique : si plusieurs fichiers d'un même lot partagent un titre identique et portent un suffixe `Partie N`, la plus petite partie devient le fichier principal et les autres sont annotées `movie_part_number` dans le batch avant d'être enregistrées comme `MoviePart`.

**Rattacher des parties déjà transférées** (films traités avant l'activation de cette fonctionnalité) :

```bash
# Rapport : liste les symlinks « Partie N » (N >= 2) sans entrée en base
uv run python -m src.main link-movie-parts

# Écriture : crée les lignes MoviePart manquantes
uv run python -m src.main link-movie-parts --apply
```

La commande `link-movie-parts` parcourt la zone `video/` à la recherche de symlinks contenant `Partie N` (N ≥ 2), retrouve le film propriétaire via son symlink de Partie 1, et crée les enregistrements `MoviePart` manquants. **Le storage n'est jamais modifié.** La commande est idempotente : une partie déjà enregistrée est ignorée.

### Films en plusieurs versions

Un film peut être conservé volontairement en plusieurs versions (ex. *Interstellar* en AV1 4K et en HEVC 2160p IMAX). CineOrg les gère comme une **fiche unique** : la version par défaut est portée par la fiche, les autres sont enregistrées dans la table `movie_versions`, chacune avec son fichier, son symlink et ses caractéristiques (résolution, codecs, langues, taille).

**Version par défaut = meilleure qualité.** À chaque rattachement, les versions sont comparées avec le score qualité des doublons (résolution, codecs, débits normalisés) ; la meilleure devient la version par défaut, celle que lance **Visionner** (et qu'utilisent Jellyfin et le partage).

**Dans l'interface web** :

- la fiche affiche un bloc **Versions** : une ligne par version (résolution · codec vidéo · codec audio · taille), la version par défaut marquée « par défaut », un bouton de lecture par ligne ;
- la vignette de la bibliothèque porte un badge **« N versions »**.

**Au transfert**, choisir « Garder les deux » sur un doublon de film rattache le nouveau fichier comme version (l'existant n'est plus envoyé au sandbox).

**Rattacher une version déjà présente** dans `video/` mais absente de la fiche :

```bash
# Simulation : affiche ce qui serait fait
uv run python -m src.main link-movie-version 3625 "/chemin/video/Films/.../Gladiator (2000) MULTi HEVC 2160p.mkv"

# Écriture : crée la version et désigne la meilleure par défaut
uv run python -m src.main link-movie-version 3625 "/chemin/video/Films/.../Gladiator (2000) MULTi HEVC 2160p.mkv" --apply
```

Le premier argument est l'identifiant de la fiche (visible dans l'URL `/library/movies/<id>`), le second le symlink de la version dans `video/`. **Le storage n'est jamais modifié.** La suppression d'une fiche retire aussi les symlinks de ses versions et les archive en corbeille ; la restauration les recrée.

### Surveillance de complétude des séries

**Objectif** : détecter les séries **incomplètes** — celles dont il manque des épisodes ou des saisons déjà diffusés, suite à un téléchargement raté/interrompu ou à la perte d'un fichier. La vérification compare la liste des épisodes attendus (déjà diffusés) à ceux réellement présents en vidéothèque.

**Critère d'incomplétude** : une série est considérée incomplète s'il lui manque **au moins un épisode dont la date de diffusion est déjà passée**. Le statut « en cours / terminée » renvoyé par TMDB n'est **pas** utilisé (jugé peu fiable). Sont exclus du décompte :

- la **saison 0** (spéciaux, hors-séries) ;
- les épisodes numérotés `SxxE00` (pilotes, récaps) ;
- les épisodes **hors-canon** (marqués `is_extra`) ;
- les épisodes **non encore diffusés** (date de diffusion future ou absente).

**Source des données** : **TVDB uniquement** en V1. Les séries sans `tvdb_id` ne sont pas évaluées et reçoivent le statut **« non vérifiable »**.

**Fichiers multi-épisodes** : certains fichiers regroupent plusieurs épisodes consécutifs (pilotes ou finales en deux parties diffusés d'un bloc), nommés `SxxE01-E02`, `SxxE01-02` ou `SxxE19-20-21`. Le dernier épisode couvert est mémorisé en base (colonne `episode_end` de la table `episodes`, renseignée au transfert depuis le nom de fichier) et **toute la plage compte comme détenue** : sans cela, la seconde moitié du fichier serait signalée comme manquante à tort. Le nom canonique conserve la plage (`Terra Nova (2011) - S01E01-E02 - …`). Garde-fou : une plage de plus de 4 épisodes est ignorée, car il s'agit presque toujours d'un faux positif de parsing (un nombre dans le titre de l'épisode, par exemple). La colonne est rétro-remplie automatiquement au premier démarrage suivant la mise à jour (migration 15) pour les fichiers déjà en vidéothèque ; **relancer ensuite `check-completeness`** pour rafraîchir les verdicts obsolètes.

**Usage CLI :**

```bash
# Vérifier la complétude de toutes les séries
uv run python -m src.main check-completeness

# Vérifier une seule série par son ID
uv run python -m src.main check-completeness --series-id <ID>
```

**Usage web** — un bouton **« Vérifier la complétude »** est disponible sur la page **Maintenance**. Il lance une vérification par lots de toutes les séries avec une barre de progression en temps réel (SSE). Le récapitulatif final propose un lien direct vers les séries incomplètes dans la bibliothèque.

**Recalcul automatique après transfert** : la complétude des séries est **recalculée automatiquement en fin de transfert**. Compléter une série incomplète (télécharger ses épisodes manquants et les transférer) met le verdict à jour sans action manuelle. La commande `check-completeness` et la maintenance web restent disponibles pour un recalcul global.

**Filtre & badge dans la bibliothèque** :

- deux cases indépendantes affinent la grille :
  - **« Épisodes manquants »** (`missing_episodes=1`) — séries dont au moins une saison détenue a des trous (épisodes déjà diffusés absents) ;
  - **« Saisons manquantes »** (`missing_seasons=1`) — séries dont au moins une saison entière est absente.

  Cocher les deux affiche l'**union** de toutes les séries incomplètes (c'est la cible du lien « Voir les séries incomplètes » du récapitulatif de maintenance). La complétude est calculée via la commande `check-completeness` ou le bouton **« Vérifier la complétude »** de la page Maintenance (confrontation aux épisodes TVDB déjà diffusés).
- un **badge ambre « Incomplet »** apparaît sur les cartes et la fiche des séries concernées ;
- la **fiche série** détaille les saisons et épisodes manquants (numéro, titre, date de diffusion).

**Qualité à rechercher** : savoir qu'il manque « S01E12 » ne dit pas en quelle version le chercher. Le cartouche affiche donc la **qualité dominante des épisodes déjà présents** — résolution, codec vidéo, codec audio, langues :

> **Qualité à rechercher** — `1080p · x264 · FR + EN`

Le calcul se fait **par saison** (les saisons récentes sont souvent mieux encodées que les anciennes) : une saison dont les manques se cherchent dans une autre qualité que le reste de la série obtient sa propre ligne. Quand toutes les saisons concernées coïncident, une seule ligne « Série » est affichée. Une saison sans métadonnées emprunte le profil de la série, et les saisons entièrement absentes reçoivent ce même profil.

Quand la valeur dominante représente moins des deux tiers du lot, la mention **« qualité hétérogène »** est ajoutée : la cible reste indicative, mais la saison mélange plusieurs encodages. Si aucune métadonnée technique n'est connue, l'encart n'apparaît pas du tout plutôt que d'afficher une cible vide.

**Exporter la liste des manques** : le cartouche porte un bouton **« Copier la liste »** qui place dans le presse-papiers les manques de la série, qualité comprise — une ligne par manque, prête à coller dans une recherche :

```
Terra Nova (2011) S01E11 — 1080p · x264 · FR + EN
```

Pour l'inventaire complet du parc, la commande `missing-episodes` produit la même chose pour toutes les séries incomplètes :

```bash
# Inventaire de tous les manques (une ligne chacun)
uv run python -m src.main missing-episodes

# Une seule série
uv run python -m src.main missing-episodes --series-id <ID>

# Détail complet (titre d'épisode, date de diffusion) dans un tableur
uv run python -m src.main missing-episodes --format csv -o manques.csv
```

Le format `text` sert à chercher, le format `csv` à inventorier : il porte en plus le titre de l'épisode et sa date de diffusion. Une saison entièrement absente donne une ligne `Saison 02 (complète)`. L'inventaire s'appuie sur les **verdicts persistés** : lancer `check-completeness` d'abord si les dernières vérifications datent.

**Revérifier une série depuis sa fiche** : le cartouche « Pourquoi cette série est incomplète » porte un bouton **« Revérifier »** qui relance la vérification TVDB pour cette seule série et met le cartouche (et le badge « Incomplet ») à jour sur place, sans recharger la page. Utile quand le verdict est **périmé** : il est persisté en base et n'est recalculé automatiquement qu'en fin de transfert, donc une série complétée par un autre chemin (ré-association, import manuel, correction de fiche) continue d'afficher d'anciens épisodes comme manquants alors qu'ils figurent bien dans la liste des saisons. Si TVDB ne répond pas, un message d'échec s'affiche et le verdict précédent est conservé.

**Limite connue (V1)** : seules les séries disposant d'un `tvdb_id` sont évaluées. Un repli sur TMDB est prévu ultérieurement pour couvrir les séries sans identifiant TVDB.

## Intégration Jellyfin

CineOrg peut générer un arbre de symlinks dédié à Jellyfin, accompagné de fichiers de métadonnées NFO, pour que le mediacenter identifie chaque film et chaque série de façon fiable sans requête réseau.

### Synchronisation Jellyfin

La commande `jellyfin-sync` génère un **arbre de symlinks dédié** ainsi que des fichiers **NFO** (métadonnées XML) à partir de la base CineOrg. Jellyfin lit les IDs TMDB/TVDB/IMDb directement dans les NFO — sans deviner, sans série zappée.

**Répertoire cible** : variable d'environnement `CINEORG_JELLYFIN_DIR` (défaut : `/media/Serveur/JellyfinLib`).

```bash
# Générer l'arbre Jellyfin complet (films + séries)
uv run cineorg jellyfin-sync

# Simuler sans écrire aucun fichier
uv run cineorg jellyfin-sync --dry-run

# Films uniquement
uv run cineorg jellyfin-sync --movies-only

# Séries uniquement
uv run cineorg jellyfin-sync --series-only

# Supprimer de l'arbre Jellyfin les entrées absentes de la base
uv run cineorg jellyfin-sync --prune
```

**Options :**

| Option | Description |
|--------|-------------|
| `--movies-only` | Traite uniquement les films |
| `--series-only` | Traite uniquement les séries |
| `--dry-run` | Simule sans modifier ni créer aucun fichier |
| `--prune` | Supprime de l'arbre Jellyfin les entrées absentes de la base CineOrg |

**Exemple de sortie (dry-run) :**

```
Films liés : 5853 / Séries liées : 1022 (épisodes : 20572) / Ignorés : 39
```

**Structure générée :**

```
JellyfinLib/
├── Films/
│   └── Inception (2010)/
│       ├── Inception (2010).mkv        → symlink vers storage/
│       └── movie.nfo                   # IDs TMDB/IMDb + métadonnées complètes
│
└── Series/
    └── Breaking Bad (2008)/
        ├── tvshow.nfo                  # métadonnées série + IDs
        └── Saison 01/
            ├── Breaking Bad (2008) S01E01.mkv   → symlink vers storage/
            └── Breaking Bad (2008) S01E01.nfo   # métadonnées épisode
```

La structure est **à plat** : un dossier par film (indépendant de la classification genre/subdivision de `video/`), une arborescence `Saison NN/` par série. Les films multi-parties utilisent le suffixe `- cd2`, `- cd3`, etc.

**Contenu des NFO :** titre, année, synopsis, genres, durée, notes TMDB et IMDb, note personnelle, réalisateur(s), casting, affiche, collection/saga. Les corrections manuelles CineOrg (`*_override`) priment sur les valeurs API.

**Chaîne de repli pour les sources :**
1. `realpath(symlink_path)` — cible résolue du symlink `video/`
2. `file_path` — chemin physique direct issu de la base
3. Entrée ignorée et listée dans le rapport (sans interruption de la commande)

La commande est **idempotente** : elle peut être relancée à tout moment pour intégrer le nouveau contenu ou recréer des fichiers manquants.

**Périmètre :** films et séries gérés par CineOrg uniquement (documentaires, musiques et autres types non inclus).

### Brancher Jellyfin

**1. Lancer le conteneur Docker :**

```bash
docker run -d \
  --name jellyfin \
  --restart=unless-stopped \
  -p 8096:8096 \
  -v /home/jp/jellyfin/config:/config \
  -v /home/jp/jellyfin/cache:/cache \
  -v /media/Serveur/JellyfinLib:/media/Serveur/JellyfinLib:ro \
  -v /media/NAS64:/media/NAS64:ro \
  -v /media/Serveur:/media/Serveur:ro \
  jellyfin/jellyfin
```

Les montages `/media/NAS64` et `/media/Serveur` en lecture seule permettent à Jellyfin de résoudre les symlinks de `JellyfinLib/` vers les fichiers physiques stockés sur ces volumes.

**2. Configurer les bibliothèques (interface web `http://<serveur>:8096`) :**

| Bibliothèque | Type Jellyfin | Répertoire |
|---|---|---|
| Films | *Films* | `/media/Serveur/JellyfinLib/Films` |
| Séries | *Séries/Émissions* | `/media/Serveur/JellyfinLib/Series` |

> Le dossier généré s'appelle `Series` (sans accent, par cohérence avec le stockage CineOrg) ; le nom d'affichage de la bibliothèque dans Jellyfin peut rester « Séries ».

**3. Activer la lecture des NFO locaux :**

Dans les paramètres de chaque bibliothèque Jellyfin, activer **« Lecture des fichiers de métadonnées locaux NFO »** comme source prioritaire, et régler la langue des métadonnées sur **fr**.

Avec les NFO actifs, Jellyfin n'interroge pas les serveurs distants pour identifier les contenus : les IDs TMDB/TVDB/IMDb inscrits dans les fichiers garantissent une identification fiable, même pour les titres ambigus ou les séries peu connues.

**4. Accès distant via Tailscale (regarder hors du réseau local) :**

Pour regarder la bibliothèque depuis un téléphone en 4G/5G ou sur un autre Wi-Fi, on relie le serveur et les appareils nomades par un **tailnet privé** [Tailscale](https://tailscale.com/). Le trafic passe par un tunnel WireGuard chiffré : **rien n'est exposé sur Internet** et le conteneur Docker reste inchangé (Jellyfin écoute déjà sur `0.0.0.0:8096`).

1. **Créer un compte** sur [login.tailscale.com/start](https://login.tailscale.com/start) (offre *Personal* gratuite ; connexion via Google/GitHub/…). **Retenir le fournisseur d'identité choisi** : tous les appareils doivent utiliser le *même* compte pour former un seul tailnet.

2. **Connecter le serveur** (Ubuntu) — installer le paquet si besoin, puis l'authentifier :
   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh   # si Tailscale n'est pas déjà installé
   sudo tailscale up --hostname=cineorg-server
   ```
   Ouvrir l'URL d'authentification affichée dans un navigateur connecté au même compte. Le serveur obtient alors une IP stable `100.x.x.x` (ex. `100.75.129.69`) et, si MagicDNS est actif, un nom lisible `cineorg-server`.

3. **Connecter chaque appareil nomade** — installer l'appli Tailscale (Play Store / App Store), se connecter au **même compte**, vérifier que l'appareil voit le serveur dans la liste.

4. **Pointer Jellyfin sur l'adresse du tailnet** — dans l'appli Jellyfin du téléphone, ajouter le serveur via son IP tailnet `http://100.x.x.x:8096` (ou son nom `http://cineorg-server:8096`). L'ancienne adresse locale `http://192.168.1.15:8096` ne fonctionne **que** sur le réseau domestique.

5. **Vérifier hors réseau local** — couper le Wi-Fi du téléphone (passer en données mobiles), s'assurer que l'interrupteur Tailscale est **actif**, puis lancer une lecture. Si elle démarre, l'accès distant est opérationnel.

> **Confort (optionnel)** : ajouter le sous-réseau Tailscale `100.64.0.0/10` aux « réseaux locaux » de Jellyfin (Tableau de bord → Réseau) pour que ces clients soient traités comme du LAN (lecture directe, moins de transcodage inutile).

### Partage SyncPlay (Partager / Départager)

Depuis une fiche film ou série de la bibliothèque web, le bouton **« Partager »** expose *temporairement* ce seul titre à un ami distant pour une séance de visionnage synchronisé ([SyncPlay](https://jellyfin.org/docs/general/server/syncplay/)). Le film (fichier unique) ou la série (intégrale, toutes saisons) est publié dans une bibliothèque Jellyfin éphémère, et le **[Tailscale Funnel](https://tailscale.com/kb/1223/funnel)** ouvre une URL *publique* le temps de la séance — l'ami n'a donc **pas** besoin d'installer Tailscale (contrairement à l'accès distant ci-dessus, qui reste réservé au propriétaire).

Au clic sur « Partager », le titre est publié puis **CineOrg attend que Jellyfin l'ait indexé** avant de valider : le bouton affiche une **bordure animée** (« en cours de préparation ») pendant le scan Jellyfin (~45 s), puis se transforme en **« Départager »** une fois le contenu réellement visible pour l'ami. Cette attente garantit que l'ami ne tombe pas sur une bibliothèque vide. Si Jellyfin n'indexe rien dans le délai imparti, un message d'erreur invite à réessayer (aucun faux « partage » n'est enregistré).

> ℹ️ Le scan est déclenché via `POST /Library/Refresh` (scan des médiathèques). Le refresh ciblé `POST /Items/{id}/Refresh` ne ré-énumère **pas** le dossier et laissait donc la bibliothèque de partage vide — c'est pourquoi le scan global est utilisé.

Le bouton **« Départager »** (sur la fiche ou via le bandeau rouge « Partage en cours » présent en haut de toutes les pages) referme le partage : la bibliothèque éphémère est vidée, le contenu dé-indexé côté Jellyfin et le Funnel coupé. Le bandeau apparaît/disparaît **immédiatement** (évènement HTMX `shareChanged`, sans attendre le rafraîchissement périodique). Le démontage est aussi **automatique** — après **30 min sans lecture** ou au bout d'un **plafond de 6 h**. Un seul titre peut être partagé à la fois (partager un nouveau titre propose de remplacer le partage courant).

**Prérequis (à faire une fois) :**

1. **Deux bibliothèques Jellyfin dédiées**, restreintes au compte de l'ami, NFO activés, « Actualiser depuis Internet = Jamais » :

   | Bibliothèque | Type Jellyfin | Répertoire |
   |---|---|---|
   | Partage Films | *Films* | `/media/Serveur/JellyfinLib/Partage/Films` |
   | Partage Séries | *Séries/Émissions* | `/media/Serveur/JellyfinLib/Partage/Series` |

2. **Un compte invité** (ex. `Alex`) : non-administrateur, accès limité à ces deux bibliothèques uniquement, **SyncPlay activé**.
3. **Une clé API Jellyfin** (Tableau de bord → Avancé → Clés API), renseignée dans le fichier `.env` du projet :

   ```bash
   CINEORG_JELLYFIN_URL=http://localhost:8096          # URL du serveur Jellyfin (défaut)
   CINEORG_JELLYFIN_API_KEY=<clé_générée>              # active la fonctionnalité de partage
   CINEORG_JELLYFIN_PARTAGE_DIR=/media/Serveur/JellyfinLib/Partage   # dossier des biblio éphémères (défaut)
   ```

4. **Opérateur Tailscale + Funnel** : le service web tourne sous l'utilisateur déclaré opérateur Tailscale (pas de `sudo`), avec le Funnel autorisé sur le tailnet (Admin console → Access controls → `nodeAttrs`/`funnel`).

**Côté ami :** lui communiquer l'URL publique du Funnel (ex. `https://cineorg-server.tail592482.ts.net`) et les identifiants du compte invité. Client recommandé : **Jellyfin Media Player** (Windows) ou l'appli Jellyfin, en rejoignant le groupe SyncPlay une fois connecté.

## Format de nommage

### Films

```
Titre (Année) Langue Codec-Audio Codec-Video Résolution.ext
```

Les caractères invisibles (marques de direction U+200E/U+200F, espaces de largeur nulle, BOM…) sont retirés du titre.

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

**CineOrg utilise l'API TVDB v4.** Les clés v3 (32 caractères hexadécimaux) sont
refusées par la v4 avec `InvalidAPIKey` : il faut générer une nouvelle clé
(format UUID) depuis le dashboard TVDB. Deux régimes de clé existent :

| Régime | Login | Configuration |
|--------|-------|---------------|
| **Project key** (souscription projet) | `apikey` seul | `CINEORG_TVDB_API_KEY` suffit |
| **User-supported key** (gratuite) | `apikey` + `pin` | non pris en charge actuellement |

L'API v3 a été retirée endpoint par endpoint (la recherche par nom renvoie 404
depuis 2025) ; la v4 est désormais le seul chemin viable.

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

La barre de navigation donne accès à toutes les sections : **Accueil**, **Import**, **Bibliothèque**, **Collections**, **Qualité**, **Maintenance** et **Configuration**.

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

Les actions sensibles (suppression de fiches, corbeille, sandbox, fusion…) et les modifications de fiche (ré-association, édition, doublon ignoré) sont réservées à la **machine maître**, c'est-à-dire le serveur lui-même : elles sont disponibles depuis son navigateur, qu'il ouvre `http://localhost:8000` ou `http://<IP-du-serveur>:8000`, et masquées (403) depuis tout autre poste.

### Tableau de bord

> ![Tableau de bord](docs/screenshots/dashboard.png)

La page d'accueil (`/`) est pensée comme un écran **« Salon »** personnalisé selon le profil spectateur actif :

- **Reprendre la lecture** : films et épisodes en cours (au-delà de **30 secondes** de lecture — les ouvertures plus courtes sont ignorées pour éviter d'encombrer la zone) avec position sauvegardée, barre de progression, bouton direct *Reprendre* et croix **`×`** en haut à droite de chaque jaquette pour retirer un titre en un clic
- **Ma liste À voir** : raccourci vers les titres mis de côté par le spectateur actif
- **Vitrine d'accueil (3 modes mémorisés)** : bascule en un clic sans rechargement entre **Ajouts récents** (derniers entrés en base), **Sorties récentes** (les plus récents par année de sortie) et **Surprends-moi** (sélection aléatoire de titres non encore vus par le spectateur actif, avec bouton *↻ Autre sélection*)
- **Bandeau d'administration discret** (machine maître uniquement) : compteurs globaux et accès rapide à l'importation des fichiers en attente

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
| **Type** | Tous, Films, Séries |
| **Genre** | Filtrer par genre (Action, Drame, Science-Fiction…) |
| **Année** | Filtrer par année de sortie |
| **Décennie** | Années 2020, 2010, 2000, 1990, 1980 ou Classiques (< 1980) |
| **Note min.** | Filtrer sur la meilleure note IMDb/TMDB (≥ 6, ≥ 7, ≥ 8) |
| **Durée max.** | Films ≤ 1h30, ≤ 2h00 ou ≤ 2h30 |
| **État** | À voir (par spectateur), Non-vus (par spectateur), Sans fichier, Sans poster, Manques séries |
| **Résolution** | 4K, 1080p, 720p, SD |
| **Codec vidéo** | x264, x265, XviD… |
| **Codec audio** | AAC, AC3, DTS, DTS-HD… |
| **Tri** | Par titre, année, note, résolution, codec vidéo ou audio |
| **Ordre** | Croissant ou décroissant |

**Recherche rapide et multi-critères (`/` ou `Ctrl+K`)** — Accessible depuis n'importe quelle page via le bouton loupe (juste avant *Bibliothèque*) ou les raccourcis `/` et `Ctrl+K`, ouvre un overlay permettant soit une recherche instantanée par titre/personne, soit une recherche combinée (Type, Note min., Décennie, Durée max., Non-vus, À voir) avec bouton *Ouvrir la grille* vers la bibliothèque filtrée. Les mêmes filtres sont également disponibles dans `/library` sous **Critères & État**.

**Cartouches déselectionnables** — Chaque filtre actif s'affiche sous forme de cartouche avec un bouton × pour le retirer. Cela permet de visualiser et gérer facilement les critères en cours.

> ![Cartouches filtre personne](docs/screenshots/library-filter-tags.png)

**Filtrage par clic** — Depuis les fiches détaillées, un clic sur un badge technique (résolution, codec), un genre, un réalisateur ou un acteur filtre automatiquement la bibliothèque sur ce critère. Les réalisateurs et acteurs sont distingués par des icônes différentes (mégaphone pour le réalisateur, buste pour l'acteur).

**Recherche étendue** — Le mode « Titre + Synopsis » permet de chercher des mots-clés dans le synopsis des films (ex : chercher « espace » trouve les films de science-fiction même si le mot n'est pas dans le titre).

**Recherche par titre alternatif** — La recherche par titre interroge aussi le titre original de la fiche et les titres alternatifs IMDb français et anglais (table `imdb_akas`, région FR/US/GB ou langue fr/en). Chercher « Le Maître du Haut-Château » trouve ainsi la série stockée sous « The Man in the High Castle », et « kamikakushi » trouve « Le Voyage de Chihiro » par son titre original. Les titres des autres langues sont volontairement ignorés : interrogés en sous-chaîne, ils noyaient les recherches courtes (« star » ramenait « Der starke Mann »). La recherche reste insensible aux accents et tolère l'écart tiret/espace. Ce repli ne s'active que pour les fiches ayant un `imdb_id` et nécessite l'import du dataset IMDb (voir `imdb import`).

Quand un résultat n'apparaît que parce qu'un de ses titres alternatifs correspond (et non son titre affiché), la carte indique le titre qui a déclenché le match (l'alias français de préférence, sinon l'anglais ou le titre original) — par exemple `aussi : « Le maître »` sous « The Master » — afin que la présence du résultat soit immédiatement compréhensible.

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
- **Bande-annonce** — bouton à la demande récupérant la bande-annonce YouTube officielle (FR prioritaire, repli EN, mise en cache) via TMDB
- **Dans votre vidéothèque** — suggestions croisées calculées 100 % localement (même saga, réalisateur/créateur, casting ou genres en commun)
- **Bouton Visionner** — placé sous la jaquette, mis en valeur en vert ; lance la lecture via mpv (ou le profil de lecteur choisi)
- **Menu « Modifier la fiche »** — sous la jaquette, un menu déroulant discret regroupe les actions rares **Corriger** (ré-association TMDB, voir section dédiée) et **Éditer** (affiche, synopsis, casting). Masquées par défaut, elles ne peuvent être déclenchées par erreur. Pour les fiches fantômes (sans fichier), ce menu propose aussi **Supprimer la fiche**.
- **Informations fichier** — panneau dépliable avec chemin storage, chemin symlink, codec, résolution, taille du fichier et IDs externes (TMDB, IMDb)

> ![Fiche détaillée série](docs/screenshots/series-detail.png)

Pour les **séries**, le menu **« Modifier la fiche »** (Corriger / Éditer) figure également sous la jaquette ; il n'y a pas de bouton Visionner global, la lecture se faisant épisode par épisode. La fiche affiche en plus :

- Le nombre de **saisons** et d'**épisodes**
- Les **badges techniques agrégés** à partir de l'ensemble des épisodes (valeurs distinctes)
- La **liste des saisons** sous forme de panneaux dépliables, chaque épisode ayant :
  - Son numéro (E01, E02…) et son titre ; quand un **résumé** est connu, le titre porte un
    chevron et le toucher déplie le résumé (le reste de la ligne lance toujours la lecture)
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
3. **Sélection** — Cliquer sur « Associer » pour remplacer l'association TMDB
4. Les métadonnées (titre, synopsis, genres, notes, jaquette) sont automatiquement mises à jour

Pour une **série**, la correction entraîne en plus trois mises à jour automatiques :

- **Complétude recalculée** — l'ancien verdict portait sur la mauvaise fiche. Le `tvdb_id` est
  re-résolu depuis l'IMDb ID de la nouvelle fiche, puis les épisodes détenus sont confrontés aux
  épisodes réellement diffusés. Sans `tvdb_id` retrouvé, la série redevient « non vérifiable »
  plutôt que de conserver un « incomplet » périmé.
- **Titres d'épisodes rafraîchis** — TMDB est la source primaire ; quand il ne renvoie qu'un
  gabarit numéroté (« Épisode 7 », fréquent en fr-FR), TVDB prend le relais car il possède
  souvent les titres français.
- **Fichiers et symlinks réalignés** — le dossier de série (`storage/` et `video/`), les fichiers
  physiques et les symlinks sont renommés d'après le nouveau titre/année et les nouveaux titres
  d'épisodes. Opération best-effort : un incident disque est journalisé sans annuler la correction,
  déjà enregistrée. Si le dossier canonique existe déjà, les fichiers sont renommés sur place sans
  déplacement de dossier.

#### Recherche par ID externe (TMDB / TVDB / IMDB)

L'overlay accepte aussi un **identifiant direct**, utile quand la recherche par titre ne
remonte pas la bonne fiche. Pour un film, TMDB et TVDB interrogent leur fournisseur. Pour une
série, la fiche proposée est **toujours une série TMDB** : l'ID TMDB est cherché parmi les
séries (un même numéro peut aussi désigner un film) et l'ID TVDB est converti par l'index
inverse `/find` de TMDB. « Aucun résultat » signifie que TMDB ne connaît pas cet ID ou qu'il
désigne un film : essayer alors l'ID TMDB de la série. L'ID IMDb passe lui aussi par `/find`.

Cet index **ne couvre pas tous les IDs IMDb** : les arcs d'anime publiés sur IMDb comme
titres distincts n'y figurent pas (`tt14986406`, *Bleach: Thousand-Year Blood War*,
renvoyait « Aucun résultat »). Un relais par TVDB prend désormais la suite quand `/find`
reste muet :

```
IMDb → /search/remoteid TVDB → ID de série TVDB → /find?external_source=tvdb_id → fiche TMDB
```

TVDB rattache par ailleurs ces IDs à une **saison** ou à un **épisode**, pas à une série :
la résolution remonte donc à la série parente via `seriesId`. L'identifiant retourné reste
un ID TMDB, comme attendu par le reste de la ré-association.

> Un ID IMDb d'arc résout vers la **série mère** (`tt14986406` → *Bleach*), ces arcs n'ayant
> pas de fiche propre chez TMDB ni TVDB. Le rattachement à la bonne saison relève du
> [garde-fou de numérotation](#garde-fou-de-numérotation--arcs-livrés-en-cours-séparés).

#### Suppression d'une fiche fantôme (doublon)

Une **fiche fantôme** est une fiche sans aucun fichier rattaché (série dont aucun épisode n'a de fichier, ou film sans fichier). Elle résulte typiquement d'un mauvais matching laissé en place après une re-analyse (ex. une série associée à tort à un mauvais résultat, puis re-validée vers la bonne fiche, l'ancienne fiche restant orpheline).

Dans ce cas seulement, un bouton **Supprimer la fiche** apparaît sur le détail. Il supprime la fiche (et ses épisodes pour une série) vers la corbeille — les fichiers physiques (`storage/`) éventuels ne sont jamais touchés. Le bouton n'apparaît **pas** sur une fiche porteuse de fichiers, et le serveur refuse la suppression dans ce cas (garde-fou).

> Pour prévenir ce type de doublon, les séries documentaires sont désormais exclues des candidats lors du matching (le dossier de téléchargement `Séries` n'en contient jamais), et la déduplication des séries se fait aussi par `tmdb_id` (et plus seulement `tvdb_id`).

Deux garde-fous évitent en amont la création de ces fiches :

- **« Changer » un fichier prêt dans l'écran Import** : la préparation du lot n'écrit rien en base (voir [Import](#import)). Renvoyer un fichier en arbitrage (mauvais match) le retire simplement du lot : aucune fiche fantôme ne peut en résulter.
- **Ré-association vers une série déjà présente** : si la série choisie existe déjà sous une autre fiche (même `tmdb_id`), une fiche sans fichier est mise à la corbeille et l'interface bascule sur la fiche existante. Une fiche avec fichiers n'est pas modifiée : la ré-association est refusée, avec un lien vers la fiche existante : réunir alors les deux fiches via la [fusion de fiches séries](#fusion-de-fiches-séries-dupliquées).

### Lecteur vidéo intégré

Le bouton **Visionner** (films) ou le bouton **play** (épisodes) lance la lecture du fichier via le lecteur configuré. Un indicateur de statut s'affiche pendant la lecture.

#### Visionner en un clic (identité par navigateur)

Chaque navigateur mémorise « qui regarde » via le sélecteur **« Vous regardez sur »**
de l'en-tête (stockage local, propre à chaque appareil — aucun réglage côté serveur,
donc plusieurs personnes peuvent regarder en même temps sans interférence).

- **Clic sur « Visionner »** : lance la vidéo directement sur votre profil, en un seul clic.
- **Chevron ▾** : choix ponctuel d'un autre lecteur ou envoi vers le mediacenter **DuneHD**,
  sans changer votre identité.

Le sélecteur propose aussi **DuneHD** : un appareil qui ne sert qu'à choisir le film du
soir (un téléphone, par exemple) peut ainsi l'adopter comme identité, et « Visionner »
envoie alors directement au mediacenter. Voir [Utilisation sur téléphone](#utilisation-sur-téléphone).

#### Lecture sur la DuneHD : chemin envoyé

La Dune lit le partage Samba du **serveur de fichiers**, qui héberge les **liens
symboliques** de l'arborescence vidéo ; les fichiers physiques sont sur le NAS de stockage.
CineOrg envoie donc à la Dune le chemin du lien (`symlink_path`, non résolu), traduit en URL
SMB par les préfixes du profil (`smb_movies_prefix`, `smb_series_prefix`) — par exemple
`/media/Serveur/Collection/Series/TV/C/…` → `smb://192.168.1.2/Series TV/TV/C/…`. Si la
fiche n'a pas de lien sur le disque, le chemin physique est utilisé en repli. Les lecteurs
mpv (local ou SSH) reçoivent toujours le fichier physique.

**Dépannage** : si la Dune affiche une horloge figée sans lancer la vidéo, l'URL SMB reçue
n'existe pas dans le partage (elle accepte la commande sans vérifier le fichier). Comparer
l'URL journalisée (`DuneHD play → …` dans `journalctl -u cineorg`) avec le partage Samba.

#### Profils spectateurs, suivi par épisode, « À voir » et reprise de lecture

- **Profils du foyer** (`CINEORG_VIEWER_PROFILES`, par défaut `JP,Patricia,Willow`) : sélecteur **Profil** dans la barre de navigation (mémorisé par cookie `cineorg_viewer`, indépendant du lecteur cible). Chaque personne conserve séparément ses films/séries/épisodes vus, ses notes personnelles, sa liste **« À voir »** (filtrable dans la bibliothèque via `watchlist=1`) et ses positions de reprise.
- **Suivi des séries** : barre d'avancement *« X / Y épisodes vus »*, bascule Vu par épisode ou pour toute une saison, et bouton rapide *« Reprendre SxxExx »* / *« Prochain épisode »*.
- **Sauvegarde et reprise automatique** :
  - **mpv local** : interrogé toutes les secondes via socket JSON IPC (`--input-ipc-server`) et relancé avec `--start=N` ; la zone *Reprendre la lecture* se met à jour automatiquement à la fermeture du lecteur.
  - **mpv distant (SSH Linux / Windows `mpv_watcher.ps1`)** : reprise via `--start=N` (ligne 2 `start=N` dans `mpv_queue.txt` sur Windows).
  - **DuneHD** : sondage périodique de `cmd=status` pendant la lecture et reprise via `position=N` (avec repli `set_playback_position`).
  - **Seuils et nettoyage** : sous **30 s**, la lecture est volontairement ignorée afin de ne pas encombrer *Reprendre la lecture* avec de simples essais ou prévisualisations rapides ; entre 30 s et 89 %, la position est mémorisée ; à partir de 90 %, le titre est marqué automatiquement **Vu** et retiré de la reprise. Un bouton **`×`** sur chaque jaquette d'accueil (ou *Effacer* sur la fiche) permet aussi de retirer manuellement un titre à tout moment.
- **Télécommande DuneHD flottante** : dès qu'une lecture tourne sur la DuneHD, une barre tactile s'affiche sur tout appareil du LAN (dont le téléphone Android) avec titre, progression, `-30s`, `Pause/Reprendre`, `+30s`, `Stop` (sauvegarde la position avant d'arrêter) et sélecteurs de pistes Audio / Sous-titres.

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

### Utilisation sur téléphone

L'interface est prévue pour **consulter la bibliothèque depuis un téléphone sur le Wi-Fi
local** (aucun accès extérieur) et lancer la lecture sur la DuneHD ou sur le téléphone.

- **Accès** : ouvrir `http://<ip-du-serveur>:8000/library/` dans Chrome.
- **Lecture** : choisir une fois **DuneHD** dans « Vous regardez sur » (mémorisé par ce
  navigateur) ; « Visionner » envoie ensuite la vidéo au mediacenter.
- **Lecture sur le téléphone** : menu ▾ → **Sur ce téléphone (VLC)**. CineOrg diffuse le
  fichier tel quel (`GET /library/<type>/<id>/stream`, sans conversion, avance rapide
  possible) et Android l'ouvre dans **VLC** (à installer depuis le Play Store), qui lit tous
  les formats (MKV, HEVC, AV1, AC3, DTS, sous-titres). Pas de reprise côté CineOrg (VLC
  mémorise la position) ; le débit Wi-Fi peut limiter les gros fichiers 4K. Cette route
  n'est accessible que sur le réseau local (le partage Funnel n'expose que Jellyfin).
- **Filtres** : sur petit écran, seuls la recherche et un bouton **Filtres** sont affichés
  (avec le nombre de filtres actifs) ; il déplie les autres réglages.
- **Consultation seule** : sur écran tactile étroit, « Partager » et « Modifier la fiche »
  sont masqués ; « Supprimer / Fusionner » est de toute façon réservé à l'accès depuis le
  serveur lui-même.

#### Icône sur l'écran d'accueil

Un manifest (`/static/manifest.json`, démarrage sur la bibliothèque) permet d'ajouter
CineOrg à l'écran d'accueil. En HTTP sur le réseau local, Chrome Android n'ouvre l'appli
en plein écran que si l'adresse est considérée comme sûre :

1. Sur le téléphone, ouvrir `chrome://flags/#unsafely-treat-insecure-origin-as-secure`.
2. Saisir `http://<ip-du-serveur>:8000`, passer l'option à **Enabled**, relancer Chrome.
3. Ouvrir la bibliothèque, menu ⋮ → **Ajouter à l'écran d'accueil** → **Installer**.

Sans ce réglage, l'icône fonctionne aussi mais ouvre un onglet Chrome classique.

### Accessibilité

L'interface vise le niveau WCAG AA :

- **Contraste** : tout texte, y compris secondaire et placeholders, atteint au moins 4,5:1 ;
  les badges posés sur les jaquettes ont un fond sombre stable et aucun texte fonctionnel
  ne descend sous 11 px.
- **Clavier** : tout s'utilise sans souris. Les sections repliables de la configuration,
  les groupes de l'arbre de transfert, les jaquettes agrandissables et les infobulles de
  résultats s'activent avec **Entrée** ou **Espace** ; l'anneau de focus est ambre.
- **Fenêtres de confirmation** : à l'ouverture, le focus entre dans la fenêtre et y reste
  (**Tab** boucle sur ses boutons) ; **Échap** la ferme et le focus revient à l'élément
  d'origine (`src/web/static/js/a11y.js`).
- **Mouvement réduit** : si le système demande de réduire les animations, les apparitions
  deviennent de simples fondus courts, sans déplacement, zoom ni reflet en boucle ; les
  indicateurs de travail en cours sont conservés.

### Thèmes

Le menu **Thème** de la barre de navigation (à côté de « Vous regardez sur ») change
l'apparence de toute l'interface :

| Thème | Ambiance |
|---|---|
| **Nuit ambrée** (par défaut) | Nuit bleutée, accent ambre, titres en Instrument Serif |
| **Cinémathèque** | Thème clair : papier crème, encre noire, filets fins, accent vermillon |
| **Velours** | Salle de cinéma Art déco : noir bordeaux, or, titres en capitales |
| **Kodachrome** | Pellicule des années 70 : tabac, orange, moutarde, sarcelle |

- Le choix est **mémorisé par navigateur** (comme « Vous regardez sur ») : chaque poste et le
  téléphone gardent le leur. Il est appliqué avant l'affichage de la page, sans flash.
- Seules les polices du thème actif sont chargées ; la barre d'état du téléphone prend la
  couleur du thème.
- Les thèmes ne changent que l'apparence (couleurs, polices, arrondis), jamais la mise en
  page. Chaque palette garde un contraste d'au moins 4,5:1 pour tout texte.
- Pour les développeurs : les thèmes sont des blocs `:root[data-theme="…"]` en tête de
  `src/web/static/css/style.css`. La couleur de marque (`--accent` : liens actifs, boutons
  principaux, « Visionner ») est distincte de l'ambre d'avertissement (`--accent-amber`).

### Import

> ![Écran Import](docs/screenshots/import.png)

L'écran **Import** (`/import`) fait entrer les téléchargements dans la bibliothèque en une seule passe : scan, arbitrage et rangement se font sans quitter la page. Il remplace les anciennes pages Traitement, Validation et Transfert ; leurs adresses (`/workflow`, `/validation`, `/transfer`) redirigent vers `/import`.

**Colonne de gauche** (au-dessus sur téléphone) : bouton **Rescanner**, heure et volume du dernier scan, filtres en pastilles (Tout · À arbitrer · Doublon · Prêts), puis les fichiers groupés par statut — les épisodes sont regroupés par série et saison. La puce indique le statut par sa couleur **et** par sa forme :

| Puce | Statut |
|------|--------|
| rond plein ambre | à arbitrer (aucun candidat assez sûr) |
| carré rose | doublon d'un contenu déjà en bibliothèque, à trancher |
| rond vide vert | prêt à ranger |

L'encart **En cours de téléchargement** liste les fichiers écartés par le [garde-fou](#garde-fou-des-téléchargements-inachevés), avec leur motif (progression Deluge, blocs vides, en-tête absent).

**Zone de droite** :

- **Vue d'ensemble** (par défaut) : bandeau « N fichiers attendent ton choix → Arbitrer », doublons avec le choix recommandé (★) en un clic et **Comparer…** (dialogue détaillé : scores qualité, résolution, codecs, débits), fichiers prêts avec leur dossier de destination, leur score et un bouton **Changer**, et les **cas particuliers** TVDB (épisodes au-delà du découpage officiel : accepter comme découpage alternatif, ignorer pour cette fois, corbeille).
- **Arbitrage d'un fichier** (clic dans la colonne ou « Arbitrer ») : taille, durée, **Visionner**, **Ignorer**, cartes candidats (affiche, score, source, genres, distribution, synopsis) avec **Choisir** — raccourcis clavier `1`, `2`… —, recherche par titre ou par ID TMDB/TVDB/IMDb (pour un épisode, les ID TMDB et IMDb sont cherchés parmi les séries seulement). Après un choix, l'écran passe au fichier suivant à arbitrer, puis revient à la vue d'ensemble.

**Écartés du rangement** : un fichier validé qui ne peut pas être rangé (épisode sans équivalent TVDB, candidat ou chemin introuvable) est listé avec la raison et un bouton **Changer**.

**Barre du bas** : « N prêts seront rangés · X à arbitrer et Y doublons restent en attente » et le bouton **Ranger les N prêts**.

#### Fonctionnement

- **Cascade série** : choisir un candidat pour un épisode applique le même choix aux autres épisodes en attente de la même série (rapprochement par identifiant du candidat, puis par titre extrait du nom de fichier). À l'inverse, **Changer** sur un épisode prêt renvoie toute la série en arbitrage.
- **Lot préparé** : les noms et destinations sont calculés pour tous les fichiers validés, en mémoire, sans rien écrire en base. Le lot est recalculé en arrière-plan après chaque choix, « Changer », scan ou rangement ; la vue affiche « En préparation » le temps du calcul, quelques secondes au plus grâce au cache des API. Les doublons déjà tranchés sont conservés. Le lot n'est jamais recalculé pendant un scan ou un rangement.
- **Un fichier en échec n'arrête pas le rangement** : il est signalé dans le compte rendu et reste en file ; les autres sont rangés et leurs fiches enregistrées. Même comportement en CLI (`process`, `validate batch`).
- **Ranger les N prêts** ne déplace **que** les fichiers prêts : les fichiers à arbitrer et les doublons non tranchés restent en attente, avec leurs choix, pour un passage suivant. Pendant le rangement, la zone de droite montre la progression en temps réel (SSE) et les conflits éventuels à trancher (collision de nom, contenu similaire).
- **Rangement** : renommage au format standard, structure de répertoires (genre/lettre/subdivision pour les films, type/lettre/titre/saison pour les séries), symlinks dans `video/`, hardlinks de seeding dans `downloads/`.
- **Fiches créées après le rangement** : une fiche film, série ou épisode n'est créée (ou mise à jour) qu'une fois son fichier réellement en place. Si l'enregistrement échoue malgré un déplacement réussi, le fichier reste à sa place et le **compte rendu** le signale (« fiche non créée », avec le rattrapage `uv run cineorg import` puis `enrich`). Même comportement en CLI (`process`, `validate batch`).
- **Compte rendu** : fichiers rangés et leur destination, fichiers non rangés en attente de ton choix (doublons à trancher, à arbitrer), fiches non créées, doublons ignorés, erreurs, téléchargements encore en cours ; boutons « Voir dans la bibliothèque » et « Vue d'ensemble ». Les fichiers réglés sortent de la file ; seuls les échecs et les conflits passés y restent.

- **Épisodes rangés seulement après un scan** : si des épisodes sont prêts, « Ranger » est refusé tant qu'aucun scan n'a réussi depuis le démarrage du service, ou tant que leur saison figure dans les « Cas particuliers ». Sans cette vérification, une saison dont un épisode est livré en deux parties serait rangée avec des numéros décalés.
- **Rescanner est incrémental** : la file n'est plus vidée. Un fichier déjà en file garde son statut et le choix fait, même pas encore rangé, sans nouvel appel aux API. Seuls les nouveaux téléchargements sont analysés et validés automatiquement. Un fichier qui n'est plus dans les téléchargements (supprimé, renommé) sort de la file ; remplacé par un fichier d'une autre taille, il est réanalysé ; et un fichier **ignoré** est réanalysé à chaque scan. La colonne indique « Scan de HH:MM · N nouveaux · M retirés ». La commande `process` garde son comportement : elle repart de zéro.

Le mode simulation n'existe plus dans l'interface web, puisque la vue d'ensemble montre déjà la destination de chaque fichier. Il reste disponible en CLI (`process --dry-run`).

### Qualité et doublons

- **Page Qualité** (`/quality`) — classe les films et épisodes selon le score qualité (résolution + codecs + bitrates). Permet d'identifier les candidats à l'upgrade (versions HD ou HDR disponibles).
- **Page Doublons** (`/duplicates`) — liste les doublons de la base (même film référencé deux fois) et les doublons physiques détectés via hash SHA-256.

### Corbeille

La **corbeille** (`/library/trash`) est une poubelle réversible : les fichiers supprimés depuis la bibliothèque y sont envoyés avec leurs métadonnées sérialisées. Possibilité de restaurer (les symlinks sont recréés si les fichiers sont toujours là) ou de vider définitivement.

La suppression est restreinte à **localhost** — le bouton est masqué depuis une machine distante, et la route DELETE retourne 403. Évite les suppressions accidentelles depuis un client non supervisé.

### Fusion de fiches séries dupliquées

Après le téléchargement de nouveaux épisodes, il arrive que ceux-ci soient rattachés à une **fiche distincte** au lieu de la fiche existante (ex. « Doctor Who » et « Doctor Who (2005) » coexistent en base). La fusion permet de réunifier les deux fiches en une seule sans toucher aux fichiers physiques.

> Cette opération est restreinte à **localhost** (même restriction que la suppression).

#### Utilisation

1. Ouvrir la **Bibliothèque** (`/library/`), filtrer sur « Séries » et rechercher le titre concerné.
2. Cliquer sur le bouton **Suppression** pour passer en mode sélection.
3. Cocher **au moins deux** fiches de type Série (le bouton **Fusionner** n'apparaît qu'à partir de deux séries cochées ; les films sélectionnés sont ignorés). Trois doublons ou plus se fusionnent en une seule opération.
4. Cliquer sur **Fusionner** dans la barre flottante.
5. Un overlay s'ouvre avec les fiches côte à côte. Un bouton radio **Conserver celle-ci** permet de choisir quelle fiche est conservée (la plus ancienne est pré-sélectionnée). Un aperçu calculé affiche, pour chaque fiche absorbée :
   - le nombre d'épisodes qui seront rattachés à la fiche conservée ;
   - les champs de métadonnées récupérés depuis la fiche absorbée (ex. `tvdb_id` manquant) ;
   - les éventuels conflits d'épisodes (même saison + même numéro dans les deux fiches) ;
   - un avertissement si les deux fiches ont des `tmdb_id` ou des années différents (risque de fusionner deux séries distinctes).
   
   Modifier la sélection radio recalcule l'aperçu pour la nouvelle fiche conservée.
6. Cliquer sur **Fusionner ▶** pour exécuter. Les fiches absorbées sont fusionnées l'une après l'autre dans la fiche conservée ; en cas d'échec en cours de route, le message indique combien de fusions ont déjà été effectuées. La page redirige vers la fiche unifiée et **le mode sélection est réinitialisé** (au retour dans la bibliothèque, par le bouton Retour ou par le menu, aucune case ne reste cochée).

#### Ce que fait la fusion

- Les épisodes de la fiche absorbée sont **rattachés à la fiche conservée**.
- Les **conflits** (même épisode présent des deux côtés) sont résolus automatiquement en conservant la version de meilleure qualité (score qualité : résolution, codec vidéo/audio, bitrate). Le fichier physique de la version écartée est conservé ; seul son symlink et sa ligne en base sont supprimés.
- Les métadonnées manquantes sur la fiche conservée (ex. `tvdb_id` nul) sont complétées par celles de la fiche absorbée.
- Les **symlinks** dans `video/` sont régénérés sous le dossier canonique de la fiche conservée (`Titre (Année)/Saison XX/…`).
- La fiche absorbée est envoyée en **corbeille** pour traçabilité.
- Les fichiers physiques dans `storage/` ne sont **jamais déplacés ni renommés**.

### Maintenance

> ![Page de maintenance](docs/screenshots/maintenance.png)

La page **Maintenance** (`/maintenance`) fournit des diagnostics en lecture seule :

- **Vérification d'intégrité** — Détecte les symlinks cassés, les fichiers storage orphelins, les entrées DB sans fichier correspondant
- **Analyse de nettoyage** — Détecte les symlinks cassés dans `video/`, les répertoires vides, les symlinks mal placés (mauvais genre, mauvaise subdivision), les problèmes de case
- **Vérifier la complétude** — Lance une vérification par lots de la [complétude des séries](#surveillance-de-complétude-des-séries) : détecte les séries auxquelles il manque des épisodes ou des saisons déjà diffusés. Le récapitulatif propose un lien vers les séries incomplètes dans la bibliothèque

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

## Versioning & releases

La version du projet est stockée dans `pyproject.toml` (`[project].version`) — **source
unique de vérité**. Le bandeau de navigation (à droite du sigle CinéOrg), le footer web et la
commande `cineorg version` l'affichent dynamiquement (helper `src/version.py`) — pratique pour
vérifier d'un coup d'œil quelle version tourne réellement après un déploiement.

### Règles SemVer (basées sur les commits conventionnels)

| Type de commit | Effet sur la version | Exemple |
|---|---|---|
| `feat:` | **MINOR** | 2.0.0 → 2.1.0 |
| `fix:` | **PATCH** | 2.0.0 → 2.0.1 |
| `feat!:` ou bloc `BREAKING CHANGE:` | **MAJOR** | 2.0.0 → 3.0.0 |
| `docs:`, `chore:`, `refactor:`, `test:`, `style:` | aucun bump | — |

### Publier une nouvelle version

```bash
uv run cz bump          # calcule le numéro depuis les commits, met à jour
                        # pyproject.toml + CHANGELOG.md, commit et crée le tag
git push --follow-tags  # publie le commit de version et le tag
```

`uv run cz bump --dry-run` permet de prévisualiser le numéro sans rien modifier.

## Dépannage

### Une saison entière reste « à arbitrer » après le scan

Elle a plus de fichiers que TVDB n'a d'épisodes. Voir « Cas particuliers » dans l'écran Import
et [Épisode livré en plusieurs parties](#épisode-livré-en-plusieurs-parties--fusion-et-renumérotation).

### « Vérification indisponible » ou bouton « Vérifier par le générique » grisé

Un outil manque pour lire le générique ; le message ou l'infobulle indique lequel. Tout installer :
`sudo apt install ffmpeg tesseract-ocr tesseract-ocr-fra`.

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
- Un fichier listé « En cours de téléchargement » est écarté par le
  [garde-fou](#garde-fou-des-téléchargements-inachevés) : attendre la fin du téléchargement
  (ou, pour une copie manuelle, vérifier qu'elle est complète)

### Un fichier reste « En préparation » dans l'écran Import

Il est en général bloqué par une erreur de préparation du lot : l'écran l'affiche, et la
cause figure dans le journal (`logs/cineorg.log`). Un nouveau choix ou « Rescanner » relance
la préparation. Pour repartir de zéro sur un fichier mal identifié, utiliser **Changer**
(voir [Import](#import)).

### Pas de résultats API

- Vérifier que les clés API sont définies dans `.env`
- Tester avec `uv run cineorg info` (affiche si les APIs sont activées)

### Aucun candidat pour les séries

Les séries sont cherchées **directement sur TVDB** (`/search?query=&type=series`), aussi bien dans le workflow `process` que dans la **recherche manuelle par titre** de l'écran Import. Les candidats portent leur identifiant TVDB natif, donc tout l'aval (titres d'épisodes, complétude) reste sur TVDB par ID.

Si aucun candidat n'apparaît :
- vérifier que `CINEORG_TVDB_API_KEY` contient bien une clé **v4** (les clés v3 sont refusées, voir [TVDB](#tvdb-séries)) ;
- essayer le titre original plutôt que le titre français, ou sans l'année ;
- à défaut, saisir directement l'ID TVDB via l'onglet de recherche par ID.

> **Historique** : l'API v3 avait retiré son endpoint de recherche par nom (`/search/series?name=` → 404), ce qui rendait l'onglet « recherche par titre » inopérant pour les séries. Un contournement passait alors par TMDB (`search_tv`) puis résolvait le `tvdb_id` via les identifiants externes. L'API v4 ayant restauré la recherche par nom, ce détour a été supprimé.

### Une release AV1 au titre composé est mal reconnue

Symptôme : `Spider-Noir.S01E07.MULTi.1080p.WEBRip.OPUS.5.1.AV1-jaaj.mkv` est cherché sous le titre « Noir » (et associé à une autre série), alors que la même release en x265 est bien reconnue.

Cause : guessit 3.8 ne connaît pas le codec AV1. La fin de nom `AV1-jaaj` n'étant pas lue comme « codec-groupe », guessit prenait le début du titre pour un groupe de release (`Spider`). Le parser déclare désormais AV1 comme codec vidéo : le titre (« Spider-Noir », « Ant-Man »…) et le codec sont extraits correctement.

Si une fiche erronée a été créée avant le correctif : la ré-associer vers la bonne série depuis sa page (voir [Suppression d'une fiche fantôme](#suppression-dune-fiche-fantôme-doublon)), ou la supprimer si elle n'a aucun fichier.

### Une partie des épisodes d'une saison apparaît en films

Symptôme : au sein d'une même saison, quelques épisodes sont reconnus comme série et les autres se retrouvent en fiches films indépendantes.

Deux causes se combinaient, toutes deux corrigées :

1. Une **série homonyme plus ancienne** restait candidate tant que le numéro d'épisode tenait dans le nombre d'épisodes de *sa* saison (ex. « Miracle Workers » 2006, 5 épisodes, face à celle de 2019 qui en compte 7 : seuls les épisodes 6 et 7 étaient départagés). L'ambiguïté renvoyait les autres en validation manuelle. Le [filtrage par année alignée](#garde-fous-contre-les-séries-homonymes) tranche désormais ce cas.
2. La validation manuelle par **ID IMDB** produit un candidat de source `tmdb_tv`, que le transfert rangeait en film. Voir [Garde-fou de type](#garde-fou-de-type--un-épisode-ne-peut-pas-devenir-un-film).

Si des fiches films fantômes subsistent d'une exécution antérieure, elles se suppriment depuis leur page de détail (bouton de suppression de fiche fantôme, qui envoie la fiche à la corbeille).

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

### Nouveaux épisodes d'une série sur une fiche distincte

Après un téléchargement, les épisodes apparaissent dans la bibliothèque sous une deuxième fiche (ex. « Doctor Who » et « Doctor Who (2005) ») au lieu d'être rattachés à la fiche existante. Cela se produit quand le matching TMDB/TVDB a créé une nouvelle entrée légèrement différente.

→ Utiliser la **fusion de fiches séries** depuis la bibliothèque web (voir [Fusion de fiches séries dupliquées](#fusion-de-fiches-séries-dupliquées)).

### Mes séries apparaissent toutes « non vérifiables »

La [surveillance de complétude](#surveillance-de-complétude-des-séries) ne s'appuie que sur TVDB en V1. Si toutes les séries ressortent « non vérifiables », la cause probable est l'absence de `tvdb_id` sur les fiches, ou une clé API TVDB non configurée.

```bash
# Renseigner les tvdb_id manquants
uv run cineorg enrich-tvdb-ids

# Puis relancer la vérification
uv run python -m src.main check-completeness
```

Vérifier aussi que la clé `CINEORG_TVDB_API_KEY` est bien définie dans `.env` (`uv run cineorg info` indique si l'API TVDB est activée).

### Une série est dite incomplète alors que le fichier manquant existe

L'épisode signalé manquant est souvent regroupé avec le précédent dans **un seul fichier** (`SxxE01-E02`, `SxxE01-02`, `SxxE19-20-21`). CineOrg mémorise la plage couverte dans la colonne `episode_end` et la compte comme détenue en entier (voir [Surveillance de complétude](#surveillance-de-complétude-des-séries)) — mais le verdict persisté peut dater d'avant ce remplissage.

→ Relancer la vérification pour la série (bouton **« Revérifier »** sur sa fiche, ou `check-completeness --series-id <ID>`).

Si le verdict reste « incomplet », il s'agit d'un manque réel : comparer la durée totale détenue au nombre d'épisodes attendus lève le doute (un fichier double dure environ deux fois la durée d'un épisode).

### Un contenu n'apparaît pas dans Jellyfin

- Relancer `jellyfin-sync` : la commande est idempotente et rattrape tout nouveau contenu en base.
  ```bash
  uv run cineorg jellyfin-sync
  ```
- Utiliser `--dry-run` pour diagnostiquer les ignorés (entrées sans fichier source résolvable).
- Vérifier que les montages Docker (`/media/NAS64`, `/media/Serveur`) sont accessibles depuis le conteneur et que les symlinks de `JellyfinLib/` se résolvent bien vers les fichiers physiques.
- Si le contenu est présent dans `JellyfinLib/` mais absent de l'interface Jellyfin, forcer un scan de la bibliothèque concernée depuis `http://<serveur>:8096` (Tableau de bord → bibliothèque → scanner).
- Vérifier que la variable `CINEORG_JELLYFIN_DIR` pointe vers le bon répertoire (`uv run cineorg info`).

### Jellyfin inaccessible à distance (4G / autre réseau)

- Vérifier que l'interrupteur **Tailscale est actif** sur le téléphone (sans tunnel, pas d'accès hors LAN).
- L'appli Jellyfin doit pointer sur l'**adresse du tailnet** (`http://100.x.x.x:8096` ou `http://cineorg-server:8096`), **pas** sur l'ancienne adresse locale `192.168.1.15:8096` (qui ne marche que sur le réseau domestique).
- Confirmer côté serveur que les deux machines sont sous le **même compte** et que Jellyfin répond sur l'IP tailnet :
  ```bash
  tailscale status
  curl -s -o /dev/null -w "%{http_code}\n" http://<IP-tailnet-serveur>:8096/System/Info/Public
  ```
  Un `200` confirme que Jellyfin est joignable via le tailnet.

### Le partage (« Partager ») ne s'expose pas

Si le bouton « Partager » échoue ou si l'ami n'atteint pas l'URL publique :

- **Clé API manquante** : vérifier que `CINEORG_JELLYFIN_API_KEY` est bien défini dans `.env` (sans cette clé, le partage est désactivé). Tester la clé : `curl -s -o /dev/null -w "%{http_code}\n" -H "X-Emby-Token: <clé>" http://localhost:8096/System/Info` doit renvoyer `200`.
- **Funnel indisponible** : le service doit tourner sous l'utilisateur opérateur Tailscale. Vérifier l'état du Funnel : `tailscale funnel status`. Si la commande échoue, contrôler l'autorisation Funnel dans la console d'administration Tailscale.
- **L'ami ne voit rien** : s'assurer que le compte invité a bien accès aux bibliothèques *Partage Films* / *Partage Séries* (et à elles seules), et que la séance n'a pas été démontée automatiquement (30 min sans lecture / plafond 6 h) — dans ce cas, relancer « Partager ». Depuis la correction de l'indexation, « Partager » attend que le contenu soit réellement indexé avant de basculer sur « Départager » ; si le bouton reste en attente puis affiche une erreur, c'est que le scan Jellyfin n'a pas abouti dans le délai — vérifier que le scan des médiathèques n'est pas déjà en cours/bloqué (Jellyfin → Tableau de bord → Tâches planifiées → *Analyser la médiathèque*).

### Sauvegarder la base de données (mode WAL)

La base SQLite `cineorg.db` fonctionne en mode **WAL** (`journal_mode=wal`), accompagné des fichiers compagnons `cineorg.db-wal` et `cineorg.db-shm`. Une simple copie `cp cineorg.db …` pendant que le service tourne peut omettre les transactions récentes encore présentes dans `cineorg.db-wal`.

Pour une sauvegarde cohérente à chaud (même serveur actif) :

```bash
# Méthode recommandée : API de sauvegarde en ligne SQLite
sqlite3 cineorg.db ".backup 'cineorg.db.bak-$(date +%Y%m%d-%H%M%S)'"

# Alternative compactée (crée une copie propre sans fichiers -wal/-shm)
sqlite3 cineorg.db "VACUUM INTO 'cineorg.db.bak-$(date +%Y%m%d-%H%M%S)';"
```

### Base de données corrompue

```bash
# Sauvegarder et recréer
mv cineorg.db cineorg.db.backup
uv run cineorg import  # Réimporter la vidéothèque
```

### Fichier classé dans le mauvais genre

Le genre est déterminé par la **hiérarchie de priorité**. Si un film "Action/Drame" est dans "Action" au lieu de "Drame", c'est le comportement attendu (Action a une priorité plus élevée).

Si les genres ont été corrigés en base mais que le symlink est resté dans l'ancien répertoire :

```bash
# Détecter et corriger les symlinks mal placés
uv run cineorg cleanup --fix
```

## Licence

MIT
