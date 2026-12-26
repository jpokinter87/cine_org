# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Langue / Language

**Français obligatoire** pour :
- Tous les échanges avec l'utilisateur
- Les docstrings et commentaires dans le code
- Les messages émis par le programme (logs, erreurs, CLI)
- La documentation générée (.md, README, etc.)

Les noms de variables, fonctions et classes restent en anglais (convention Python).

## Environnement Python

**IMPORTANT** : Ce projet utilise `uv` comme gestionnaire de dépendances. Toujours utiliser `uv run` pour exécuter les commandes Python :

```bash
uv run pytest ...
uv run python -m src.main ...
uv run ruff check ...
```

Ne jamais essayer d'utiliser `python3` ou `pyenv` directement - les dépendances sont gérées par `uv`.

## Project Overview

CineOrg is a personal video library management application that:
- Scans download directories for video files
- Extracts metadata via guessit and mediainfo
- Validates and enriches info via TMDB (movies) and TVDB (TV shows) APIs
- Renames files according to a standardized format
- Organizes files in structured directories (by genre for movies, alphabetically for TV shows)
- Creates symlinks for media centers

## Development Commands

```bash
# Install dependencies
uv sync

# Run tests
uv run pytest

# Run tests with coverage
uv run pytest --cov=src --cov-report=html --cov-report=term-missing

# Run a single test file
uv run pytest tests/unit/test_parser.py -v

# Check minimum coverage (fails if < 90%)
uv run pytest --cov=src --cov-fail-under=90

# Start dev server
uv run uvicorn src.web.app:app --reload

# Run CLI
uv run python -m src.main --help
```

## Code Architecture

Hexagonal: `src/core/` (entities, ports), `src/adapters/` (API, CLI, parsing),
`src/services/` (business logic), `src/infrastructure/persistence/` (SQLite). The `process`
workflow in `src/services/workflow/` is the reference for every ingestion path.

### Key Design Patterns

- **Extensible API clients**: `MediaAPIClient` interface for adding new providers (TMDB, TVDB, future AniDB)
- **Symlink-only reorganization**: Subdivision operations (>50 files) only affect `video/` symlinks, never `storage/` physical files
- **Separate import/enrichment**: Import scans existing library; API enrichment is a separate batch operation with rate limiting

### Scoring System

Movies: 50% title similarity + 25% year match + 25% duration match
- Auto-validation: score >= 85% AND unique result

TV Shows: 100% title similarity (no duration validation)

### File Naming Conventions

Movies: `{Title} ({Year}) {Language} {AudioCodec} {VideoCodec} {Resolution}.{ext}`
TV: `{Title} ({Year}) - {SxxExx} - {EpisodeTitle} - {Language} {AudioCodec} {VideoCodec} {Resolution}.{ext}`

### Directory Organization

- Movies: `storage/Films/{Genre}/{Letter}/{Subdivision}/`
- TV Shows: `storage/Séries/{Letter}/{Subdivision}/{Title} ({Year})/Saison XX/`
- Symlinks mirror this structure in `video/`

## Bonnes pratiques post-implémentation

Après chaque nouvelle fonctionnalité intégrée (nouvelle commande CLI, nouveau service, changement de comportement visible), **mettre à jour le README.md** : documenter la commande/fonctionnalité (usage, options, exemples, explication du fonctionnement). Ajouter une entrée dans la table des matières si pertinent, et mentionner la fonctionnalité dans la section Dépannage si applicable.

## Versioning

La version vit dans `pyproject.toml` (`[project].version`), lue par `src/version.py`
(web + CLI). Pour publier : `uv run cz bump` (commitizen calcule le SemVer depuis les
commits conventionnels, écrit pyproject + uv.lock (provider `uv`) + CHANGELOG, tag). Règles : `feat:` → minor,
`fix:` → patch, `BREAKING CHANGE:`/`feat!:` → major. Ne pas bumper à la main.

## Testing Strategy (TDD)

- Write tests BEFORE implementation code
- Mock all TMDB/TVDB API calls (use `respx` for httpx)
- Each test must be independent and isolated
- Target coverage: 90%+ overall, 95%+ for core modules (parser, matcher, renamer)

Test fixtures in `tests/fixtures/`: sample files, mocked API responses, pre-filled test databases.

## Configuration

Configuration via variables d'environnement `CINEORG_*` ou fichier `.env` (`src/config.py`, `pydantic-settings`), éditable depuis `/config` (machine maître) :
- Chemins : `downloads_dir`, `storage_dir`, `video_dir`, `sandbox_dir`, `jellyfin_dir`, `jellyfin_partage_dir`, `imdb_cache_path`
- APIs & intégrations : `tmdb_api_key`, `tvdb_api_key`, `jellyfin_url`, `jellyfin_api_key`, `deluge_*`
- Traitement : `min_file_size_mb` (100), `max_files_per_subdir` (50), `match_score_threshold` (85), `hardlink_retention_days` (90)
