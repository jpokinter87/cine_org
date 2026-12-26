# TODO — Feuille de route CineOrg (`v2.40+`)

Ce document reflète les chantiers restants à partir de la version `v2.40.2`.

---

## Terminé récemment

- ✅ **Lot 1 — Fondation, sécurité & performances** :
  - Base dédiée `imdb_cache.db` (`imdb_ratings` + `imdb_akas` filtrée FR/EN), `ATTACH DATABASE` automatique, commande `cineorg imdb migrate-cache` (`cineorg.db` réduite de 5,4 Go → 27 Mo).
  - Contrôle d'accès machine maître (`master_only` / `require_master`) sur `/config`, `/import`, `/quality/suspicious/confirm`, `/workflow/anomalies/*`, `/transfer/resolve-conflict` et masquage de la navigation admin hors machine maître (`/share` reste accessible sur le LAN).
  - Autonomie hors-ligne : `htmx.min.js` (v2.0.4) servi localement depuis `/static/vendor/`.
  - Élimination des requêtes N+1 (`/library/collections`, `JellyfinSyncService`) et cache auto-invalidé des facettes `/library`.
  - Zéro erreur `ruff check src tests` et migration de tous les `datetime.utcnow()` vers `utcnow()`.
- ✅ **Lot 2 — Refactoring & exploitation** :
  - Découpage de `src/web/routes/maintenance.py` en sous-package `src/web/routes/maintenance/` (`helpers`, `check`, `cleanup`, `trash`, `sandbox`).
  - Généralisation de `session_scope()` dans les routes web et migrations SQLite versionnées (`PRAGMA user_version`).
  - Page `/config` complétée (Jellyfin, Deluge, Sandbox, rétention hardlinks) + tests de connexion HTMX.
  - CLI structurée par panneaux (`rich_help_panel`), CI GitHub Actions (`.github/workflows/ci.yml`), mise à jour de la documentation et suppression de `requirements.txt`.

---

## Prochains chantiers planifiés

### Lot 3 — Profils spectateurs, reprise de lecture & télécommande DuneHD

- **Profils spectateurs légers** (sans mot de passe, mémorisés par navigateur : JP, Patricia, Willow) :
  - Statut *Vu* par film, série et **épisode** (bouton « Prochain épisode non vu », « Marquer la saison comme vue »).
  - Notes personnelles et liste **« À voir »** (*watchlist*) par spectateur.
  - **Sauvegarde de la position de lecture et reprise** à l'endroit exact d'arrêt (`mpv` local via socket IPC + `--start`, DuneHD via polling `cmd=status` + `set_playback_position`).
- **Télécommande DuneHD mobile** : barre « En lecture » en bas d'écran (Play/Pause, Stop, ±30 s, changement de piste audio et sous-titres).

### Lot 4 — Accueil « Salon » & découverte

- **Accueil orienté foyer** : ajouts récents, bloc « Reprendre la lecture », sélection du soir (pépites non vues), bandeau gestionnaire discret (machine maître uniquement).
- **Découverte enrichie** :
  - Bouton **Bande-annonce** sur les fiches film/série et dans l'arbitrage `/import`.
  - Recommandations croisées 100 % locales (même saga, même réalisateur, genres communs).
  - Filtres avancés dans `/library` (note minimale, décennie, durée maximale, statut Vu / À voir / Coups de cœur).
  - Recherche rapide globale (`/` ou `Ctrl+K`) avec autocomplétion HTMX.

---

## Hors périmètre actuel

- Intégration AniDB/MAL (architecture `MediaAPIClient` extensible si besoin ultérieur).
- Transcodage / streaming vidéo intégré (délégué à `mpv`, DuneHD, VLC Android ou Jellyfin).
- Exposition publique permanente sur Internet (seul le partage éphémère Jellyfin via Tailscale Funnel est prévu).
