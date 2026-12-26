"""
Route de la page de configuration.

Affiche et permet de modifier les paramètres de l'application (répertoires, clés API,
seuils de traitement, logging) via le fichier .env.
"""

import asyncio
import html
import re
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ...config import Settings, _ENV_FILE
from ...player_profiles import (
    add_profile,
    delete_profile,
    load_profiles,
    set_active_profile,
    update_profile,
)
from ..deps import master_only, templates

router = APIRouter()

# Champs éditables groupés par section
_SECTIONS = [
    {
        "id": "paths",
        "title": "Répertoires",
        "icon": "folder",
        "fields": [
            {
                "key": "downloads_dir",
                "label": "Téléchargements",
                "desc": "Dossier scanné pour les nouveaux fichiers",
                "type": "path",
                "hint": "Dossier où tes outils de téléchargement déposent les fichiers vidéo. CineOrg le scanne pour détecter les nouveautés, parser les noms et les proposer à la validation. Les fichiers restent ici tant qu'ils ne sont pas validés et transférés vers le stockage.",
            },
            {
                "key": "storage_dir",
                "label": "Stockage",
                "desc": "Zone physique de stockage des fichiers organisés",
                "type": "path",
                "hint": "Dossier racine où les fichiers validés sont déplacés (renommés) et rangés en sous-dossiers Films/{Genre}/{Lettre}/ et Séries/{Lettre}/{Titre}/Saison XX/. C'est ici que vivent physiquement tes vidéos — ne pas toucher manuellement.",
            },
            {
                "key": "video_dir",
                "label": "Vidéo",
                "desc": "Zone de symlinks pour le médiacenter",
                "type": "path",
                "hint": "Dossier de symlinks pointant vers le stockage, consommé par les médiacenters (Jellyfin, Plex…) et le lecteur web. Peut être réorganisé sans risque par Maintenance > Nettoyage : seuls les liens symboliques sont affectés, les fichiers physiques restent intacts.",
            },
            {
                "key": "sandbox_dir",
                "label": "Sandbox orphelins",
                "desc": "Optionnel — par défaut {storage_dir}/.sandbox",
                "type": "path",
                "optional": True,
                "hint": "Dossier d'isolation des fichiers orphelins ou remplacés (doit être sur le même volume que le stockage pour éviter les copies réseau). Laisser vide pour utiliser {storage_dir}/.sandbox.",
            },
        ],
    },
    {
        "id": "database",
        "title": "Base de données",
        "icon": "database",
        "fields": [
            {
                "key": "database_url",
                "label": "URL de la base",
                "desc": "Connexion SQLite (lecture seule)",
                "type": "readonly",
                "hint": "Chemin de la base SQLite (ex. sqlite:///cineorg.db). Défini par la variable d'environnement CINEORG_DATABASE_URL — non modifiable via cette interface pour éviter les erreurs de connexion.",
            },
            {
                "key": "imdb_cache_path",
                "label": "Cache IMDb dédié",
                "desc": "Base SQLite imdb_ratings + imdb_akas (lecture seule)",
                "type": "readonly",
                "hint": "Chemin du fichier imdb_cache.db attaché automatiquement en lecture (CINEORG_IMDB_CACHE_PATH). Maintenu via cineorg imdb import / migrate-cache.",
            },
        ],
    },
    {
        "id": "api",
        "title": "Clés API",
        "icon": "key",
        "fields": [
            {
                "key": "tmdb_api_key",
                "label": "TMDB",
                "desc": "The Movie Database — films et séries",
                "type": "secret",
                "test_service": "tmdb",
                "hint": "Clé API de The Movie Database. Utilisée pour enrichir les films (titre, année, genres, synopsis, affiche, durée) et, en fallback, les séries. Gratuite sur themoviedb.org — créer un compte puis demander une clé API de type « Developer ».",
            },
            {
                "key": "tvdb_api_key",
                "label": "TVDB",
                "desc": "TheTVDB — séries TV",
                "type": "secret",
                "test_service": "tvdb",
                "hint": "Clé API de TheTVDB, source principale pour les séries (épisodes, saisons, titres d'épisodes). Obtenir une clé v4 sur thetvdb.com (abonnement gratuit ou payant selon l'usage).",
            },
        ],
    },
    {
        "id": "jellyfin",
        "title": "Jellyfin",
        "icon": "tv",
        "test_service": "jellyfin",
        "fields": [
            {
                "key": "jellyfin_url",
                "label": "URL du serveur",
                "desc": "Adresse locale de Jellyfin (ex. http://localhost:8096)",
                "type": "text",
                "hint": "URL de base de l'instance Jellyfin locale utilisée pour le partage éphémère et la détection de sessions actives.",
            },
            {
                "key": "jellyfin_api_key",
                "label": "Clé API Jellyfin",
                "desc": "Jeton d'API généré dans Tableau de bord → Clés API",
                "type": "secret",
                "hint": "Clé d'API Jellyfin nécessaire pour déclencher le scan de la bibliothèque de partage et suivre les sessions de lecture.",
            },
            {
                "key": "jellyfin_dir",
                "label": "Arborescence Jellyfin",
                "desc": "Dossier cible généré par cineorg jellyfin-sync",
                "type": "path",
                "hint": "Répertoire racine dans lequel cineorg jellyfin-sync crée les symlinks et fichiers .nfo pour Jellyfin.",
            },
            {
                "key": "jellyfin_partage_dir",
                "label": "Dossier de partage",
                "desc": "Bibliothèque Jellyfin dédiée au partage éphémère",
                "type": "path",
                "hint": "Dossier exposé temporairement via Jellyfin + Tailscale Funnel lors d'un partage depuis une fiche film ou série.",
            },
        ],
    },
    {
        "id": "deluge",
        "title": "Deluge (seeding)",
        "icon": "download",
        "test_service": "deluge",
        "fields": [
            {
                "key": "deluge_host",
                "label": "Hôte deluged",
                "desc": "Adresse du démon Deluge (défaut : 127.0.0.1)",
                "type": "text",
                "hint": "Adresse IP ou nom d'hôte du démon deluged utilisé pour détecter les téléchargements en cours et retirer les torrents expirés.",
            },
            {
                "key": "deluge_port",
                "label": "Port RPC",
                "desc": "Port du démon deluged (défaut : 58846)",
                "type": "number",
                "min": 1,
                "max": 65535,
                "hint": "Port RPC du démon deluged (généralement 58846).",
            },
            {
                "key": "deluge_username",
                "label": "Utilisateur RPC",
                "desc": "Identifiant présent dans ~/.config/deluge/auth",
                "type": "text",
                "hint": "Nom d'utilisateur RPC Deluge (ex. localclient). Laisser vide pour désactiver l'intégration Deluge.",
            },
            {
                "key": "deluge_password",
                "label": "Mot de passe RPC",
                "desc": "Mot de passe associé à l'utilisateur RPC",
                "type": "secret",
                "hint": "Mot de passe RPC du démon Deluge (stocké dans .env en mode 0600).",
            },
        ],
    },
    {
        "id": "processing",
        "title": "Traitement",
        "icon": "sliders",
        "fields": [
            {
                "key": "min_file_size_mb",
                "label": "Taille min. fichier (Mo)",
                "desc": "Ignorer les fichiers plus petits",
                "type": "number",
                "min": 1,
                "max": 10000,
                "hint": "Les fichiers vidéo en dessous de cette taille sont ignorés au scan (pour filtrer samples, trailers, extras). Valeur typique : 100 Mo. Les « samples » d'un téléchargement font souvent 20-50 Mo.",
            },
            {
                "key": "max_files_per_subdir",
                "label": "Max fichiers / sous-dossier",
                "desc": "Seuil de subdivision alphabétique",
                "type": "number",
                "min": 1,
                "max": 500,
                "hint": "Au-delà de ce nombre de fichiers dans une lettre (ex. Films/Action/A/), un nouveau sous-découpage alphabétique est créé (Aa-Ak, Al-An…) pour que les dossiers restent navigables. La subdivision n'affecte que les symlinks dans video/, jamais le stockage physique.",
            },
            {
                "key": "match_score_threshold",
                "label": "Seuil de validation auto (%)",
                "desc": "Score minimum pour validation automatique",
                "type": "number",
                "min": 0,
                "max": 100,
                "hint": "Score minimum (0-100) pour qu'un fichier soit validé automatiquement sans intervention. Score = 50% similarité titre + 25% année + 25% durée pour les films. En dessous du seuil, le fichier passe en validation manuelle. Valeur recommandée : 85.",
            },
            {
                "key": "hardlink_retention_days",
                "label": "Rétention hardlinks (jours)",
                "desc": "Durée avant purge des hardlinks de seeding",
                "type": "number",
                "min": 1,
                "max": 3650,
                "hint": "Nombre de jours pendant lesquels le hardlink est conservé dans downloads/ pour permettre le seeding avant d'être purgé par cineorg purge-hardlinks.",
            },
        ],
    },
    {
        "id": "logging",
        "title": "Journalisation",
        "icon": "file-text",
        "fields": [
            {
                "key": "log_level",
                "label": "Niveau de log",
                "desc": "Verbosité des journaux",
                "type": "select",
                "options": ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
                "hint": "Niveau minimum des messages enregistrés. DEBUG = tout (verbeux, utile pour diagnostiquer). INFO = défaut équilibré. WARNING/ERROR = seulement les anomalies (production).",
            },
            {
                "key": "log_file",
                "label": "Fichier de log",
                "desc": "Chemin du fichier journal",
                "type": "text",
                "hint": "Chemin où écrire les logs (ex. logs/cineorg.log). Créé automatiquement s'il n'existe pas. Les logs sont aussi affichés dans la console en plus du fichier.",
            },
            {
                "key": "log_rotation_size",
                "label": "Taille rotation",
                "desc": "Taille maximale avant rotation",
                "type": "text",
                "hint": "Taille maximale du fichier de log avant rotation (nouveau fichier créé). Formats acceptés : « 10 MB », « 500 KB », « 1 GB ». Au-delà, le fichier actuel est archivé.",
            },
            {
                "key": "log_retention_count",
                "label": "Rétention",
                "desc": "Nombre de fichiers de log conservés",
                "type": "number",
                "min": 1,
                "max": 100,
                "hint": "Nombre maximum de fichiers de log historiques conservés après rotation. Les plus anciens sont supprimés automatiquement.",
            },
        ],
    },
]

# Mapping des clés .env vers les clés Settings
_ENV_PREFIX = "CINEORG_"
_SECRET_KEYS = frozenset(
    {"tmdb_api_key", "tvdb_api_key", "jellyfin_api_key", "deluge_password"}
)
_TESTABLE_SERVICES = frozenset({"tmdb", "tvdb", "jellyfin", "deluge"})


def _mask_secret(value: str | None) -> str:
    """Masque une clé API en ne montrant que les 4 derniers caractères."""
    if not value:
        return ""
    if len(value) <= 4:
        return "••••"
    return "••••" + value[-4:]


def _get_path_status(path: Path) -> dict:
    """Vérifie l'existence d'un répertoire et retourne le statut."""
    exists = path.exists()
    is_dir = path.is_dir() if exists else False
    return {"exists": exists, "is_dir": is_dir}


def _build_field_data(settings: Settings) -> list[dict]:
    """Construit les données des sections avec valeurs actuelles et statuts."""
    sections = []
    for section in _SECTIONS:
        section_data = {**section, "fields": []}
        for field in section["fields"]:
            value = getattr(settings, field["key"], "")
            field_data = {**field, "value": str(value) if value is not None else ""}

            if field["type"] == "path":
                if value:
                    field_data["status"] = _get_path_status(Path(str(value)))
                elif field.get("optional"):
                    field_data["status"] = None
                else:
                    field_data["status"] = _get_path_status(Path())

            if field["type"] == "secret":
                field_data["masked"] = _mask_secret(str(value) if value else None)
                field_data["is_set"] = value is not None and str(value).strip() != ""
                # Ne jamais exposer la valeur brute d'un secret au template HTML
                field_data["value"] = ""

            section_data["fields"].append(field_data)
        sections.append(section_data)
    return sections


def _read_env_lines() -> list[str]:
    """Lit le fichier .env et retourne les lignes."""
    if _ENV_FILE.exists():
        return _ENV_FILE.read_text(encoding="utf-8").splitlines()
    return []


def _write_env(updates: dict[str, str]) -> None:
    """Met à jour le fichier .env de façon atomique en préservant commentaires et structure."""
    import os
    import tempfile

    # Rejeter toute tentative d'injection de ligne dans .env
    for key, val in updates.items():
        if any(ch in val for ch in ("\r", "\n", "\x00")):
            raise ValueError(f"Valeur invalide (caractère de contrôle) pour {key}")

    lines = _read_env_lines()
    updated_keys = set()
    new_lines = []

    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            # Ligne de type KEY=VALUE
            if "=" in stripped:
                key = stripped.split("=", 1)[0].strip()
                env_key = (
                    key.replace(_ENV_PREFIX, "").lower()
                    if key.startswith(_ENV_PREFIX)
                    else None
                )
                if env_key and env_key in updates:
                    new_lines.append(f"{key}={updates[env_key]}")
                    updated_keys.add(env_key)
                else:
                    new_lines.append(line)
            else:
                new_lines.append(line)
        else:
            new_lines.append(line)

    # Ajouter les clés manquantes à la fin
    for key, value in updates.items():
        if key not in updated_keys:
            env_key = f"{_ENV_PREFIX}{key.upper()}"
            new_lines.append(f"{env_key}={value}")

    content = "\n".join(new_lines) + "\n"
    _ENV_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(_ENV_FILE.parent), prefix=".env.tmp.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, _ENV_FILE)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _validate_form(form_data: dict) -> dict[str, str]:
    """Valide les données du formulaire. Retourne un dict d'erreurs par champ."""
    errors = {}

    # Valider les champs numériques
    for key in (
        "min_file_size_mb",
        "max_files_per_subdir",
        "match_score_threshold",
        "hardlink_retention_days",
        "deluge_port",
        "log_retention_count",
    ):
        if key in form_data and form_data[key].strip():
            try:
                val = int(form_data[key])
                if (
                    key
                    in (
                        "min_file_size_mb",
                        "max_files_per_subdir",
                        "hardlink_retention_days",
                        "log_retention_count",
                    )
                    and val < 1
                ):
                    errors[key] = "Doit être supérieur à 0"
                elif key == "match_score_threshold" and (val < 0 or val > 100):
                    errors[key] = "Doit être entre 0 et 100"
                elif key == "deluge_port" and (val < 1 or val > 65535):
                    errors[key] = "Doit être entre 1 et 65535"
            except ValueError:
                errors[key] = "Valeur numérique attendue"

    # Valider les chemins non vides
    for key in ("downloads_dir", "storage_dir", "video_dir"):
        if key in form_data and not form_data[key].strip():
            errors[key] = "Le chemin ne peut pas être vide"

    return errors


@router.get("/config")
async def config_page(request: Request, saved: int = 0):
    """Affiche la page de configuration."""
    if (denied := master_only(request)) is not None:
        return denied
    settings = Settings()
    sections = _build_field_data(settings)
    profiles_data = load_profiles()

    return templates.TemplateResponse(
        request,
        "config/index.html",
        {
            "sections": sections,
            "saved": saved == 1,
            "profiles": profiles_data.get("profiles", []),
            "active_profile": profiles_data.get("active", "Local"),
        },
    )


@router.post("/config")
async def config_save(request: Request):
    """Sauvegarde les paramètres modifiés dans le fichier .env."""
    if (denied := master_only(request)) is not None:
        return denied
    form = await request.form()
    form_data = dict(form)

    # Valider
    errors = _validate_form(form_data)
    for key, val in form_data.items():
        if isinstance(val, str) and any(ch in val for ch in ("\r", "\n", "\x00")):
            errors[key] = "Caractère de retour à la ligne interdit"
    if errors:
        settings = Settings()
        sections = _build_field_data(settings)
        profiles_data = load_profiles()
        return templates.TemplateResponse(
            request,
            "config/index.html",
            {
                "sections": sections,
                "saved": False,
                "errors": errors,
                "form_data": form_data,
                "profiles": profiles_data["profiles"],
                "active_profile": profiles_data["active"],
            },
        )

    # Construire les mises à jour (ignorer les clés API non modifiées)
    updates = {}
    editable_keys = set()
    for section in _SECTIONS:
        for field in section["fields"]:
            if field["type"] != "readonly":
                editable_keys.add(field["key"])

    for key in editable_keys:
        if key not in form_data:
            continue
        value = form_data[key].strip()

        # Pour les secrets : si la valeur commence par "••••" ou est vide, inchangé
        if key in _SECRET_KEYS:
            if value.startswith("••••") or value == "":
                continue

        # Champ chemin optionnel vide (ex. sandbox_dir) : ne pas écrire une valeur vide
        if key == "sandbox_dir" and value == "":
            continue

        updates[key] = value

    if updates:
        _write_env(updates)

    # Recharger la configuration et les clients API singletons en mémoire
    container = request.app.state.container
    container.config.reset()
    for provider_name in ("tmdb_client", "tvdb_client", "jellyfin_client"):
        provider = getattr(container, provider_name, None)
        if provider is not None and hasattr(provider, "reset"):
            provider.reset()

    return RedirectResponse(url="/config?saved=1", status_code=303)


# ── Routes HTMX pour les profils lecteur ────────────────────────────

_IP_REGEX = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


def _profiles_fragment(request: Request, error: str | None = None) -> str:
    """Génère le fragment HTML de la section profils lecteur."""
    profiles_data = load_profiles()
    return templates.TemplateResponse(
        request,
        "config/player_profiles.html",
        {
            "profiles": profiles_data.get("profiles", []),
            "active_profile": profiles_data.get("active", "Local"),
            "profile_error": error,
        },
    )


def _validate_profile_form(form_data: dict) -> tuple[dict | None, str | None]:
    """Valide les données d'un profil. Retourne (profil_normalisé, None) ou (None, message).

    - Nettoie les champs (strip + "" → None pour les optionnels).
    - Pour type=dunehd : exige ip (format IPv4) et préfixes SMB (commençant par smb://).
    - Pour type=mpv : exige un nom ; si target=remote, ssh_host et ssh_user requis.
    """

    def _get(key: str) -> str:
        return str(form_data.get(key, "") or "").strip()

    name = _get("name")
    if not name:
        return None, "Le nom du profil est requis."

    ptype = _get("type") or "mpv"
    if ptype not in ("mpv", "dunehd"):
        return None, f"Type de profil inconnu : {ptype}"

    profile: dict = {"name": name, "type": ptype}

    if ptype == "dunehd":
        ip = _get("ip")
        smb_movies = _get("smb_movies_prefix")
        smb_series = _get("smb_series_prefix")
        if not ip:
            return None, "L'IP du Dune est requise pour un profil dunehd."
        if not _IP_REGEX.match(ip):
            return None, f"L'IP « {ip} » n'est pas au format attendu (ex. 192.168.1.4)."
        if not smb_movies:
            return None, "Le préfixe SMB films est requis pour un profil dunehd."
        if not smb_movies.startswith("smb://"):
            return None, "Le préfixe SMB films doit commencer par « smb:// »."
        if not smb_series:
            return None, "Le préfixe SMB séries est requis pour un profil dunehd."
        if not smb_series.startswith("smb://"):
            return None, "Le préfixe SMB séries doit commencer par « smb:// »."
        profile.update(
            {
                "ip": ip,
                "smb_movies_prefix": smb_movies,
                "smb_series_prefix": smb_series,
                "command": None,
                "target": None,
                "ssh_host": None,
                "ssh_user": None,
                "local_path_prefix": None,
                "remote_path_prefix": None,
            }
        )
    else:
        target = _get("target") or "local"
        ssh_host = _get("ssh_host") or None
        ssh_user = _get("ssh_user") or None
        if target == "remote":
            if not ssh_host:
                return None, "L'hôte SSH est requis pour une cible distante."
            if not ssh_user:
                return None, "L'utilisateur SSH est requis pour une cible distante."
        profile.update(
            {
                "command": _get("command") or "mpv",
                "target": target,
                "ssh_host": ssh_host,
                "ssh_user": ssh_user,
                "local_path_prefix": _get("local_path_prefix") or None,
                "remote_path_prefix": _get("remote_path_prefix") or None,
                "ip": None,
                "smb_movies_prefix": None,
                "smb_series_prefix": None,
            }
        )

    return profile, None


@router.post("/config/player-profiles/active")
async def profile_set_active(request: Request):
    """Change le profil actif."""
    if (denied := master_only(request)) is not None:
        return denied
    form = await request.form()
    name = form.get("name", "")
    if name:
        set_active_profile(name)
    return _profiles_fragment(request)


@router.post("/config/player-profiles/add")
async def profile_add(request: Request):
    """Ajoute un nouveau profil."""
    if (denied := master_only(request)) is not None:
        return denied
    form = await request.form()
    profile, error = _validate_profile_form(dict(form))
    if error:
        return _profiles_fragment(request, error=error)
    add_profile(profile)
    return _profiles_fragment(request)


@router.post("/config/player-profiles/{name}/edit")
async def profile_edit(request: Request, name: str):
    """Modifie un profil existant."""
    if (denied := master_only(request)) is not None:
        return denied
    form = await request.form()
    form_data = dict(form)
    form_data.setdefault("name", name)
    profile, error = _validate_profile_form(form_data)
    if error:
        return _profiles_fragment(request, error=error)
    update_profile(name, profile)
    return _profiles_fragment(request)


@router.post("/config/player-profiles/{name}/delete")
async def profile_delete(request: Request, name: str):
    """Supprime un profil (sauf 'Local')."""
    if (denied := master_only(request)) is not None:
        return denied
    delete_profile(name)
    return _profiles_fragment(request)


async def _probe_service(service: str, settings: Settings) -> tuple[bool, str]:
    """Vérifie la joignabilité d'une intégration externe (sans jamais exposer de secret)."""
    import httpx

    if service == "tmdb":
        if not settings.tmdb_enabled:
            return False, "Clé API TMDB non configurée"
        key = (settings.tmdb_api_key or "").strip()
        is_jwt = key.startswith("eyJ")
        headers = {"Authorization": f"Bearer {key}"} if is_jwt else {}
        params = {} if is_jwt else {"api_key": key}
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                "https://api.themoviedb.org/3/configuration",
                headers=headers,
                params=params,
            )
            if resp.status_code == 200:
                return True, "TMDB joignable (authentification valide)"
            return False, f"TMDB a répondu HTTP {resp.status_code}"

    if service == "tvdb":
        if not settings.tvdb_enabled:
            return False, "Clé API TVDB non configurée"
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(
                "https://api4.thetvdb.com/v4/login",
                json={"apikey": (settings.tvdb_api_key or "").strip()},
            )
            if resp.status_code == 200:
                return True, "TVDB joignable (jeton v4 obtenu)"
            return False, f"TVDB a répondu HTTP {resp.status_code}"

    if service == "jellyfin":
        if not settings.jellyfin_api_enabled:
            return False, "Clé API Jellyfin non configurée"
        from ...adapters.api.jellyfin_client import JellyfinClient

        jf = JellyfinClient(settings.jellyfin_url, settings.jellyfin_api_key)
        try:
            sessions = await asyncio.wait_for(jf.get_active_sessions(), timeout=5.0)
            return True, f"Jellyfin joignable ({len(sessions)} session(s))"
        finally:
            await jf.close()

    if service == "deluge":
        if not settings.deluge_enabled:
            return False, "Identifiants Deluge non configurés"
        from ...adapters.torrent.deluge_client import DelugeTorrentClient

        client = DelugeTorrentClient.from_settings(settings)
        torrents = await asyncio.to_thread(client.list_torrents)
        return True, f"Deluge joignable ({len(torrents)} torrent(s))"

    return False, f"Service inconnu : {service}"


@router.post("/config/test-connection/{service}", response_class=HTMLResponse)
async def config_test_connection(request: Request, service: str):
    """Teste la connexion vers TMDB, TVDB, Jellyfin ou Deluge (HTMX, maître seul)."""
    if (denied := master_only(request)) is not None:
        return denied
    if service not in _TESTABLE_SERVICES:
        return HTMLResponse(
            '<span class="config-test-badge config-test-err">Service inconnu</span>',
            status_code=400,
        )

    settings = Settings()
    try:
        ok, message = await _probe_service(service, settings)
    except Exception as exc:
        ok, message = False, f"Échec : {type(exc).__name__}"

    css_class = "config-test-ok" if ok else "config-test-err"
    return HTMLResponse(
        f'<span class="config-test-badge {css_class}">{html.escape(message)}</span>'
    )
