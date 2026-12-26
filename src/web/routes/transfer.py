"""
Transfert des fichiers validés, au service de l'écran Import.

Prépare le lot des transferts (en mémoire, reconstruit quand il est périmé),
exécute le rangement avec progression SSE et résolution interactive des
conflits. L'ancienne page Transfert redirige vers /import.
"""

import asyncio
import itertools
import json
import os
import re
import shutil
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from starlette.responses import StreamingResponse

from loguru import logger

from src.services.transferer import ConflictType
from src.utils.helpers import parse_candidates


router = APIRouter(prefix="/transfer")


# ═══════════════════════════════════════
# Structures de données
# ═══════════════════════════════════════

# Réponses possibles à un doublon ou à un conflit de rangement
DuplicateChoice = Literal["keep_old", "keep_old_trash", "keep_new", "keep_both", "skip"]


class BatchPrepareProgress:
    """État de progression partagé pour la préparation du batch."""

    def __init__(self) -> None:
        self.current: int = 0
        self.total: int = 0
        self.filename: str = ""
        self.message: str = "Initialisation…"
        self.complete: bool = False
        self.error: Optional[str] = None


class TransferProgress:
    """État de progression partagé entre le transfert et le SSE."""

    def __init__(self) -> None:
        self.current: int = 0
        self.total: int = 0
        self.filename: str = ""
        self.message: str = "Initialisation…"
        self.complete: bool = False
        self.error: Optional[str] = None

        # Conflit en attente de résolution
        self.conflict_pending: bool = False
        self.conflict_data: Optional[dict] = None
        self.conflict_choice: Optional[str] = None
        self.conflict_event: asyncio.Event = asyncio.Event()

        # Arrêt du service : finir le fichier en cours, enregistrer, puis sortir
        self.stop_requested: bool = False

        # Mode simulation
        self.dry_run: bool = False

        # Compteurs finaux
        self.transferred: int = 0
        self.duplicates_ignored: int = 0
        self.conflicts_resolved: int = 0
        self.errors: int = 0

        # Détails par fichier
        self.transferred_files: list[str] = []
        self.transferred_details: list[dict] = []  # {name, storage, symlink}
        self.duplicate_files: list[str] = []
        self.error_files: list[str] = []


def _format_size(size_bytes: int) -> str:
    """Formate une taille en octets en chaîne lisible."""
    if size_bytes >= 1_073_741_824:
        return f"{size_bytes / 1_073_741_824:.1f} Go"
    if size_bytes >= 1_048_576:
        return f"{size_bytes / 1_048_576:.0f} Mo"
    return f"{size_bytes / 1024:.0f} Ko"


def _get_sandbox_dir(settings) -> Path:
    """Retourne le répertoire sandbox pour les anciennes versions remplacées."""
    sandbox = getattr(settings, "sandbox_dir", None)
    if sandbox:
        return Path(sandbox)
    # Fallback : .sandbox dans la zone de stockage
    storage = getattr(settings, "storage_dir", None)
    if storage:
        return Path(storage) / ".sandbox"
    return Path("/tmp/cineorg_sandbox")


def _get_trash_dir(settings) -> Path:
    """Retourne la corbeille pour les sources rejetées (« garder l'ancien »)."""
    storage = getattr(settings, "storage_dir", None)
    if storage:
        return Path(storage) / ".trash"
    return Path("/tmp/cineorg_trash")


def _trash_source(
    source: Path, trash_dir: Path, downloads_root: Optional[Path] = None
) -> Path:
    """Déplace une source rejetée (fichier ou dossier) vers la corbeille.

    En cas de collision de nom, suffixe le nom. Nettoie ensuite les dossiers
    parents devenus vides jusqu'à (sans l'inclure) downloads_root.

    Returns:
        Le chemin de destination dans la corbeille.
    """
    trash_dir.mkdir(parents=True, exist_ok=True)
    dest = trash_dir / source.name
    if dest.exists() or dest.is_symlink():
        stem, suffix = source.stem, source.suffix
        i = 1
        while dest.exists() or dest.is_symlink():
            dest = trash_dir / f"{stem}_{i}{suffix}"
            i += 1

    parent = source.parent
    shutil.move(str(source), str(dest))

    # Nettoyer les dossiers parents vidés, sans franchir downloads_root
    if downloads_root is not None:
        root = Path(downloads_root).resolve()
        cur = parent.resolve()
        while cur != root and root in cur.parents:
            try:
                cur.rmdir()  # ne supprime que si vide
            except OSError:
                break
            cur = cur.parent

    return dest


def _clear_settled_pendings(container, settled: list[dict]) -> None:
    """
    Retire de la file de validation les éléments réglés par le transfert.

    Supprime la PendingValidation puis son VideoFile (même ordre que le
    nettoyage du dry-run CLI), pour que l'écran Import ne les reprenne pas.
    """
    pending_repo = container.pending_validation_repository()
    video_file_repo = container.video_file_repository()
    seen: set[str] = set()
    for transfer in settled:
        pending = transfer.get("pending")
        if pending is None or not pending.id or pending.id in seen:
            continue
        seen.add(pending.id)
        try:
            pending_repo.delete(pending.id)
            video_file = getattr(pending, "video_file", None)
            if video_file is not None and video_file.id:
                video_file_repo.delete(video_file.id)
        except Exception as e:
            logger.warning("Retrait de la file échoué pour {} : {}", pending.id, e)


def _free_names(
    destination: Path, symlink_dest: Optional[Path]
) -> tuple[Path, Optional[Path]]:
    """Premier suffixe « (2) », « (3) »… libre à la fois dans storage/ et video/."""
    for n in itertools.count(2):
        names = [
            p.with_name(f"{p.stem} ({n}){p.suffix}") if p else None
            for p in (destination, symlink_dest)
        ]
        if not any(p and os.path.lexists(p) for p in names):
            return names[0], names[1]
    raise AssertionError("inatteignable")


def _maybe_trash_source(transfer: dict, choice: str, settings, dry_run: bool) -> None:
    """Déplace la source en corbeille si le choix est « keep_old_trash »."""
    if choice != "keep_old_trash" or dry_run:
        return
    source = transfer.get("source")
    if not source:
        return
    try:
        downloads = getattr(settings, "downloads_dir", None)
        _trash_source(
            Path(source),
            _get_trash_dir(settings),
            downloads_root=Path(downloads) if downloads else None,
        )
    except Exception as e:
        logger.warning("Échec mise en corbeille de la source {} : {}", source, e)


def _resolve_storage_path(existing_dir: Path, storage_dir: Path) -> Path | None:
    """
    Trouve le vrai chemin storage en suivant les symlinks dans existing_dir.

    existing_dir est dans video_dir et contient des symlinks vers storage.
    On suit un symlink pour retrouver le répertoire storage réel,
    ce qui évite les problèmes de casse ou de noms différents.
    """
    # Chercher un symlink dans le dossier (récursivement pour les séries)
    try:
        for item in existing_dir.rglob("*"):
            if item.is_symlink():
                target = item.resolve()
                if target.exists():
                    # Remonter jusqu'au dossier correspondant à existing_dir
                    # Compter la profondeur relative du symlink par rapport à existing_dir
                    rel_depth = len(item.relative_to(existing_dir).parts) - 1
                    storage_path = target.parent
                    for _ in range(rel_depth):
                        storage_path = storage_path.parent
                    # Vérifier que c'est bien dans storage_dir
                    try:
                        storage_path.relative_to(storage_dir)
                    except ValueError:
                        continue
                    # Garde-fou : vérifier que ce n'est pas un répertoire de
                    # subdivision (contenant plusieurs séries/films). Un répertoire
                    # de contenu valide contient des fichiers vidéo ou des dossiers
                    # "Saison", pas d'autres répertoires de séries.
                    if _is_subdivision_path(storage_path):
                        logger.warning(
                            "Resolve storage: {} résolu vers subdivision {}, ignoré",
                            existing_dir,
                            storage_path,
                        )
                        continue
                    return storage_path
    except (PermissionError, OSError) as e:
        logger.warning("Erreur parcours symlinks dans {}: {}", existing_dir, e)

    return None


def _is_subdivision_path(path: Path) -> bool:
    """Vérifie si un chemin est un répertoire de subdivision (pas de contenu).

    Un répertoire de subdivision contient d'autres répertoires de séries/films.
    Un répertoire de contenu contient des fichiers vidéo ou des dossiers 'Saison'.
    """
    if not path.is_dir():
        return False

    try:
        subdirs = [d for d in path.iterdir() if d.is_dir()]
    except PermissionError:
        return False

    # S'il contient un dossier "Saison", c'est un répertoire de série → pas subdivision
    for d in subdirs:
        if d.name.lower().startswith("saison"):
            return False

    # S'il contient des fichiers vidéo directement, c'est du contenu
    from ...utils.constants import VIDEO_EXTENSIONS

    for item in path.iterdir():
        if item.is_file() and item.suffix.lower() in VIDEO_EXTENSIONS:
            return False

    # S'il contient plusieurs sous-répertoires qui eux-mêmes ont du contenu,
    # c'est une subdivision
    content_dirs = 0
    for d in subdirs:
        # Vérifier si le sous-dossier contient du contenu (fichiers ou Saison)
        try:
            has_content = any(
                f.is_file() or f.name.lower().startswith("saison") for f in d.iterdir()
            )
            if has_content:
                content_dirs += 1
            if content_dirs >= 2:
                return True
        except PermissionError:
            continue

    return False


def _sandbox_existing(
    existing_dir: Path,
    sandbox_dir: Path,
    storage_dir: Path,
    video_dir: Path,
    *,
    episode_key: str | None = None,
) -> bool:
    """
    Déplace les fichiers existants (storage + symlinks video) vers le sandbox.

    existing_dir est dans video_dir (symlinks). On suit les symlinks pour
    trouver le vrai chemin storage, puis on déplace et supprime les symlinks.

    Pour les séries, si episode_key est fourni (ex: "S01E03"), seuls les
    fichiers de cet épisode sont sandboxés au lieu du dossier entier.
    Pour les films, tout le dossier est déplacé (comportement original).

    Retourne True si l'existant a pu être isolé dans le sandbox (ou s'il ne
    contenait plus aucune cible vivante, ses symlinks cassés étant alors
    nettoyés), False si l'opération a été bloquée par un garde-fou
    (anti-subdivision, dossier multi-vidéos ou cible vivante non résolue).
    """
    sandbox_dir.mkdir(parents=True, exist_ok=True)

    # Cas 0 : film rangé à plat (existing_dir pointe vers le fichier/symlink lui-même)
    if existing_dir.is_symlink() or existing_dir.is_file():
        storage_file = (
            existing_dir.resolve() if existing_dir.is_symlink() else existing_dir
        )
        if storage_file.exists() and storage_file.is_file():
            try:
                rel = storage_file.relative_to(storage_dir.resolve())
            except ValueError:
                try:
                    rel = storage_file.relative_to(storage_dir)
                except ValueError:
                    rel = Path(storage_file.name)
            dest = sandbox_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists() or dest.is_symlink():
                counter = 1
                stem, suffix = dest.stem, dest.suffix
                while dest.exists() or dest.is_symlink():
                    dest = dest.parent / f"{stem} ({counter}){suffix}"
                    counter += 1
            shutil.move(str(storage_file), str(dest))
            logger.info("Sandbox (fichier) : {} → {}", storage_file, dest)
        if existing_dir.is_symlink():
            existing_dir.unlink()
            logger.info("Symlink supprimé : {}", existing_dir)
        return True

    # 1. Trouver le vrai chemin storage via les symlinks
    storage_path = _resolve_storage_path(existing_dir, storage_dir)

    if not storage_path or not storage_path.exists() or not storage_path.is_dir():
        if not existing_dir.exists():
            return True

        # Distinguer un dossier protégé/non résolu contenant encore des cibles
        # vivantes (subdivision rejetée, fichier hors storage_dir) d'un dossier
        # ne contenant que des symlinks cassés (rien à protéger).
        entries = list(existing_dir.rglob("*"))
        has_live = any(
            (item.is_symlink() and item.resolve().exists())
            or (not item.is_symlink() and item.is_file())
            for item in entries
        )
        if has_live:
            logger.warning(
                "Sandbox bloqué : {} contient des cibles vivantes non résolues vers storage",
                existing_dir,
            )
            return False

        if episode_key:
            pattern = re.compile(re.escape(episode_key) + r"(?!\d)", re.IGNORECASE)
            for item in entries:
                if item.is_symlink() and pattern.search(item.name):
                    item.unlink()
                    logger.info("Symlink cassé supprimé : {}", item)
        else:
            for item in entries:
                if item.is_symlink():
                    item.unlink()
                    logger.info("Symlink cassé supprimé : {}", item)
            # Nettoyer les sous-dossiers devenus vides puis existing_dir
            for subdir in sorted(
                (p for p in existing_dir.rglob("*") if p.is_dir()),
                key=lambda p: len(p.parts),
                reverse=True,
            ):
                try:
                    subdir.rmdir()
                except OSError:
                    pass
            try:
                existing_dir.rmdir()
            except OSError:
                pass
        logger.info(
            "Sandbox : aucun fichier storage vivant pour {} — symlinks cassés nettoyés",
            existing_dir,
        )
        return True

    # Garde-fou critique : ne JAMAIS sandboxer un répertoire de subdivision
    if _is_subdivision_path(storage_path):
        logger.error(
            "BLOQUÉ: tentative de sandbox sur un répertoire de subdivision {} "
            "(source: {}). Opération annulée pour protéger la vidéothèque.",
            storage_path,
            existing_dir,
        )
        return False

    try:
        relative = storage_path.relative_to(storage_dir)
    except ValueError:
        relative = Path(storage_path.name)

    if episode_key:
        # Séries : ne sandboxer que les fichiers de l'épisode spécifique
        # « S01E10 » ne doit pas emporter « S01E100 »
        pattern = re.compile(re.escape(episode_key) + r"(?!\d)", re.IGNORECASE)
        moved = 0
        for item in storage_path.rglob("*"):
            if item.is_file() and pattern.search(item.name):
                item_rel = item.relative_to(storage_dir)
                dest = sandbox_dir / item_rel
                if os.path.lexists(dest):
                    # Une ancienne version y est déjà : ne pas l'écraser
                    dest, _ = _free_names(dest, None)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(item), str(dest))
                moved += 1
                logger.info("Sandbox (épisode) : {} → {}", item, dest)
        # Supprimer les symlinks correspondants dans video_dir
        for item in existing_dir.rglob("*"):
            if item.is_symlink() and pattern.search(item.name):
                item.unlink()
                logger.info("Symlink supprimé : {}", item)
        if moved == 0:
            logger.warning(
                "Sandbox: aucun fichier {} trouvé dans {}", episode_key, storage_path
            )
        return True
    else:
        # Films : garde-fou anti-subdivision — ne jamais déplacer un dossier contenant >1 vidéo
        from ...utils.constants import VIDEO_EXTENSIONS

        video_files = [
            f
            for f in storage_path.rglob("*")
            if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS
        ]
        if len(video_files) > 1:
            logger.error(
                "BLOQUÉ: tentative de sandbox sur un dossier contenant {} vidéos ({}). "
                "Opération annulée pour protéger la vidéothèque.",
                len(video_files),
                storage_path,
            )
            return False

        # Déplacer tout le dossier dédié au film unique
        dest = sandbox_dir / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(storage_path), str(dest))
        logger.info("Sandbox (storage) : {} → {}", storage_path, dest)

        # Supprimer le répertoire de symlinks dans video_dir
        if existing_dir.exists() and existing_dir.is_dir():
            shutil.rmtree(str(existing_dir))
            logger.info("Symlinks supprimés : {}", existing_dir)
        return True


def _write_transfer_log(details: list[dict], storage_dir: Path) -> None:
    """Écrit un fichier JSON de log des transferts effectués."""
    from datetime import datetime

    log_dir = storage_dir / ".transfer_logs"
    log_dir.mkdir(exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = log_dir / f"transfer_{timestamp}.json"
    log_data = {
        "timestamp": datetime.now().isoformat(),
        "count": len(details),
        "files": details,
    }
    try:
        log_file.write_text(json.dumps(log_data, ensure_ascii=False, indent=2))
        logger.info("Log de transfert : {}", log_file)
    except Exception as e:
        logger.warning("Impossible d'écrire le log de transfert : {}", e)


def new_group_stats(transfers: list[dict]) -> dict[str, dict]:
    """
    Par groupe doublon : nombre et taille des nouveaux fichiers, et taille de
    chaque fichier existant concerné (les épisodes d'une série se cumulent).
    """
    _new_group_stats: dict[str, dict] = {}  # group_key → {count, total_size}
    for t in transfers:
        if t.get("has_duplicate"):
            gk = f"{t.get('title', '')}|{t.get('year')}"
            source = t.get("source")
            size = source.stat().st_size if source and source.exists() else 0
            if gk not in _new_group_stats:
                _new_group_stats[gk] = {"count": 0, "total_size": 0, "existing": {}}
            _new_group_stats[gk]["count"] += 1
            _new_group_stats[gk]["total_size"] += size
            for info in getattr(t.get("duplicate_match"), "existing_files", None) or []:
                _new_group_stats[gk]["existing"][info.path] = info.size_bytes

    return _new_group_stats


def duplicate_info_for(t: dict, group_stats: dict[str, dict]) -> Optional[dict]:
    """Infos d'affichage d'un doublon (existant contre nouveau), ou None."""
    duplicate_match = t.get("duplicate_match")
    duplicate_info = None
    if t.get("has_duplicate") and duplicate_match:
        quality = duplicate_match.quality
        gk = f"{t.get('title', '')}|{t.get('year')}"
        new_stats = group_stats.get(gk, {"count": 1, "total_size": 0})
        existing = new_stats.get("existing") or {
            f.path: f.size_bytes for f in duplicate_match.existing_files
        }
        existing_count = len(existing)
        existing_total = sum(existing.values())
        existing_avg = existing_total // existing_count if existing_count else 0
        new_count = new_stats["count"]
        new_avg = new_stats["total_size"] // new_count if new_count else 0

        duplicate_info = {
            "existing_title": duplicate_match.existing_title,
            "existing_dir": str(duplicate_match.existing_dir),
            "similarity_reason": duplicate_match.similarity_reason,
            "existing_file_count": existing_count,
            "existing_total_size": _format_size(existing_total),
            "existing_avg_size": _format_size(existing_avg),
            "new_file_count": new_count,
            "new_total_size": _format_size(new_stats["total_size"]),
            "new_avg_size": _format_size(new_avg),
        }
        if quality:
            duplicate_info.update(
                {
                    "quality_existing": quality.existing_score,
                    "quality_new": quality.new_score,
                    "recommended": quality.recommended,
                    "existing_resolution": quality.existing_breakdown.get(
                        "resolution", "?"
                    ),
                    "existing_video_codec": quality.existing_breakdown.get(
                        "video_codec", "?"
                    ),
                    "existing_audio_codec": quality.existing_breakdown.get(
                        "audio_codec", "?"
                    ),
                    "existing_video_bitrate": quality.existing_breakdown.get(
                        "video_bitrate", "?"
                    ),
                    "existing_audio_bitrate": quality.existing_breakdown.get(
                        "audio_bitrate", "?"
                    ),
                    "new_resolution": quality.new_breakdown.get("resolution", "?"),
                    "new_video_codec": quality.new_breakdown.get("video_codec", "?"),
                    "new_audio_codec": quality.new_breakdown.get("audio_codec", "?"),
                    "new_video_bitrate": quality.new_breakdown.get(
                        "video_bitrate", "?"
                    ),
                    "new_audio_bitrate": quality.new_breakdown.get(
                        "audio_bitrate", "?"
                    ),
                }
            )

    return duplicate_info


# ═══════════════════════════════════════
# Logique de transfert web
# ═══════════════════════════════════════


async def stop_transfer(app_state, timeout: float = 60.0) -> None:
    """
    Arrêt du service pendant un rangement : laisse finir le fichier en cours et
    enregistrer les fiches, le reste du lot attendra le prochain démarrage.
    """
    task = getattr(app_state, "transfer_task", None)
    progress = getattr(app_state, "transfer_progress", None)
    if task is None or task.done() or progress is None:
        return
    progress.stop_requested = True
    progress.conflict_event.set()  # un conflit affiché : fichier passé
    await asyncio.wait({task}, timeout=timeout)


CONFLICT_TIMEOUT = 1800.0  # secondes laissées à l'utilisateur pour trancher


async def _wait_for_choice(progress: TransferProgress, name: str) -> Optional[str]:
    """
    Attend le choix de l'utilisateur sur le conflit affiché.

    Sans réponse à temps, le fichier est passé. Dans tous les cas l'événement
    finit posé : le flux SSE qui l'attend aussi repart.
    """
    try:
        await asyncio.wait_for(progress.conflict_event.wait(), timeout=CONFLICT_TIMEOUT)
        choice = progress.conflict_choice
    except asyncio.TimeoutError:
        logger.warning("Conflit sans réponse pour {} — passé", name)
        choice = "skip"
    finally:
        progress.conflict_pending = False
        progress.conflict_data = None
        progress.conflict_choice = None
        progress.conflict_event.set()
    return choice


async def _run_web_transfer(
    container,
    transfers: list[dict],
    progress: TransferProgress,
    *,
    dry_run: bool = False,
) -> None:
    """
    Exécute les transferts avec gestion des conflits et progression.

    En mode dry_run, simule le transfert sans toucher au système de fichiers.

    Pour chaque transfert :
    1. Vérifie les conflits (DUPLICATE / NAME_COLLISION)
    2. Si DUPLICATE → ignore automatiquement
    3. Si NAME_COLLISION ou SIMILAR_CONTENT → pause pour résolution
    4. Sinon → transfer_file()
    """
    try:
        settings = container.config()
        transferer = container.transferer_service(
            storage_dir=settings.storage_dir,
            video_dir=settings.video_dir,
        )

        storage_dir = settings.storage_dir
        video_dir = settings.video_dir
        mode_label = "Simulation" if dry_run else "Transfert"
        progress.total = len(transfers)
        progress.message = f"{mode_label} de {len(transfers)} fichier(s)…"

        def _extract_episode_key(transfer: dict) -> str | None:
            """Extrait SxxExx du nom de fichier si c'est une série."""
            if not transfer.get("is_series"):
                return None
            import re

            fn = transfer.get("new_filename", "")
            m = re.search(r"(S\d+E\d+)", fn, re.IGNORECASE)
            return m.group(1).upper() if m else None

        def _record_transfer(
            transfer: dict, name: str, dest: Path, sym: Optional[Path]
        ) -> None:
            """Enregistre les détails d'un transfert réussi."""
            progress.transferred_files.append(name)
            try:
                storage_rel = str(dest.relative_to(storage_dir))
            except ValueError:
                storage_rel = str(dest)
            symlink_rel = ""
            if sym:
                try:
                    symlink_rel = str(sym.relative_to(video_dir))
                except ValueError:
                    symlink_rel = str(sym)
            progress.transferred_details.append(
                {
                    "name": name,
                    "storage": storage_rel,
                    "symlink": symlink_rel,
                }
            )
            # Réglé : à retirer de la file
            settled.append(transfer)
            transferred.append(transfer)

        # Éléments réglés (transférés, doublon identique, ancien conservé) :
        # retirés de la file en fin de transfert. Erreurs et conflits passés y restent.
        settled: list[dict] = []
        # Seuls éléments dont la fiche est écrite. L'existence de la destination
        # ne suffit pas : c'est peut-être l'ancien fichier, conservé.
        transferred: list[dict] = []

        # Suivi des répertoires déjà déplacés vers sandbox (éviter de move N fois)
        _moved_to_sandbox: set[str] = set()

        async def _transfer_one(i: int, transfer: dict) -> None:
            """Range un élément du lot, en demandant un choix si besoin."""
            source = transfer["source"]
            destination = transfer["destination"]
            symlink_dest = transfer.get("symlink_destination")
            new_filename = transfer.get("new_filename", "")
            source_name = source.name if hasattr(source, "name") else str(source)
            display_name = new_filename or source_name

            progress.current = i + 1
            progress.filename = source_name
            progress.message = f"{mode_label} : {source_name}"

            # Posé plus bas selon le choix fait : ne rien garder d'un essai précédent
            transfer.pop("movie_version", None)

            # Vérifier les doublons pré-transfert (titres similaires existants)
            duplicate_match = transfer.get("duplicate_match")
            pre_resolution = transfer.get("duplicate_resolution")

            # Résolution pré-faite au résumé batch → exécuter sans SSE pause
            if transfer.get("has_duplicate") and duplicate_match and pre_resolution:
                if pre_resolution in ("keep_old", "keep_old_trash"):
                    progress.conflicts_resolved += 1
                    await asyncio.to_thread(
                        _maybe_trash_source, transfer, pre_resolution, settings, dry_run
                    )
                    settled.append(transfer)
                    suffix = (
                        " + source en corbeille"
                        if pre_resolution == "keep_old_trash"
                        else ""
                    )
                    progress.message = (
                        f"Doublon résolu (pré) : ancien conservé{suffix} "
                        f"pour {display_name}"
                    )
                    await asyncio.sleep(0.1)
                    return

                elif pre_resolution == "keep_new":
                    if dry_run:
                        progress.transferred += 1
                        _record_transfer(
                            transfer, display_name, destination, symlink_dest
                        )
                        progress.message = (
                            f"[Simulation] Remplacement (pré) : {display_name}"
                        )
                    else:
                        # Sandbox : sandboxer l'épisode spécifique (séries)
                        # ou le dossier entier (films)
                        ep_key = _extract_episode_key(transfer)
                        sandbox_key = f"{duplicate_match.existing_dir}|{ep_key or '*'}"
                        sandbox_ok = True
                        if sandbox_key not in _moved_to_sandbox:
                            try:
                                sandbox_dir = _get_sandbox_dir(settings)
                                sandbox_ok = await asyncio.to_thread(
                                    _sandbox_existing,
                                    duplicate_match.existing_dir,
                                    sandbox_dir,
                                    storage_dir,
                                    video_dir,
                                    episode_key=ep_key,
                                )
                            except Exception as e:
                                logger.warning(
                                    "Échec sandbox {} : {}",
                                    duplicate_match.existing_dir,
                                    e,
                                )
                                sandbox_ok = False
                            if sandbox_ok:
                                _moved_to_sandbox.add(sandbox_key)

                        if not sandbox_ok:
                            progress.errors += 1
                            progress.error_files.append(
                                f"{display_name} (remplacement non effectué : ancien conservé, sandbox bloqué)"
                            )
                            progress.message = f"Remplacement bloqué (ancien conservé) : {display_name}"
                            progress.conflicts_resolved += 1
                            return

                        # Transférer le nouveau fichier
                        try:
                            result = await asyncio.to_thread(
                                transferer.transfer_file,
                                source,
                                destination,
                                create_symlink=True,
                                symlink_destination=symlink_dest,
                            )
                            if result.success:
                                progress.transferred += 1
                                _record_transfer(
                                    transfer, display_name, destination, symlink_dest
                                )
                            else:
                                if result.conflict:
                                    err = (
                                        f"Conflit {result.conflict.conflict_type.value} "
                                        f"avec {result.conflict.existing_path}"
                                    )
                                else:
                                    err = result.error or "Erreur inconnue"
                                logger.warning(
                                    "Échec transfert (pré-résolu) {}: {}",
                                    source_name,
                                    err,
                                )
                                progress.errors += 1
                                progress.error_files.append(f"{display_name} ({err})")
                        except Exception as e:
                            logger.warning("Erreur transfert {}: {}", source_name, e)
                            progress.errors += 1
                            progress.error_files.append(f"{display_name} ({e})")
                    progress.conflicts_resolved += 1
                    return

                elif pre_resolution == "keep_both":
                    # Film : l'existant reste en place, le nouveau devient une
                    # version supplémentaire de la fiche. Série : l'existant
                    # est isolé dans le sandbox (comportement historique).
                    if not transfer.get("is_series"):
                        transfer["movie_version"] = True
                    elif not dry_run:
                        ep_key = _extract_episode_key(transfer)
                        sandbox_key = f"{duplicate_match.existing_dir}|{ep_key or '*'}"
                        sandbox_ok = True
                        if sandbox_key not in _moved_to_sandbox:
                            try:
                                sandbox_dir = _get_sandbox_dir(settings)
                                sandbox_ok = await asyncio.to_thread(
                                    _sandbox_existing,
                                    duplicate_match.existing_dir,
                                    sandbox_dir,
                                    storage_dir,
                                    video_dir,
                                    episode_key=ep_key,
                                )
                                if sandbox_ok:
                                    _moved_to_sandbox.add(sandbox_key)
                            except Exception as e:
                                logger.warning(
                                    "Erreur sandbox {} : {}",
                                    duplicate_match.existing_dir,
                                    e,
                                )
                                sandbox_ok = False
                        if not sandbox_ok:
                            progress.errors += 1
                            progress.error_files.append(
                                f"{display_name} (remplacement non effectué : ancien conservé, sandbox bloqué)"
                            )
                            progress.message = f"Remplacement bloqué (ancien conservé) : {display_name}"
                            progress.conflicts_resolved += 1
                            return
                    progress.conflicts_resolved += 1
                    # Le nouveau sera transféré normalement ci-dessous

                else:
                    # skip
                    progress.conflicts_resolved += 1
                    progress.message = f"Doublon passé (pré) : {display_name}"
                    await asyncio.sleep(0.1)
                    return

            # Doublon non résolu au résumé → dialogue SSE interactif (comportement existant)
            elif transfer.get("has_duplicate") and duplicate_match:
                quality = duplicate_match.quality

                progress.conflict_event.clear()
                progress.conflict_pending = True
                progress.conflict_data = {
                    "type": "similar_content",
                    "filename": display_name,
                    "existing_path": str(duplicate_match.existing_dir),
                    "existing_name": duplicate_match.existing_title,
                    "existing_size": _format_size(
                        sum(f.size_bytes for f in duplicate_match.existing_files)
                    ),
                    "new_name": display_name,
                    "new_size": _format_size(
                        source.stat().st_size if source.exists() else 0
                    ),
                    "similarity_reason": duplicate_match.similarity_reason,
                    "existing_file_count": len(duplicate_match.existing_files),
                    "transfer_index": i,
                }

                # Ajouter les scores de qualité si disponibles
                if quality:
                    progress.conflict_data.update(
                        {
                            "quality_existing": quality.existing_score,
                            "quality_new": quality.new_score,
                            "recommended": quality.recommended,
                            "existing_resolution": quality.existing_breakdown.get(
                                "resolution", "?"
                            ),
                            "existing_video_codec": quality.existing_breakdown.get(
                                "video_codec", "?"
                            ),
                            "existing_audio_codec": quality.existing_breakdown.get(
                                "audio_codec", "?"
                            ),
                            "new_resolution": quality.new_breakdown.get(
                                "resolution", "?"
                            ),
                            "new_video_codec": quality.new_breakdown.get(
                                "video_codec", "?"
                            ),
                            "new_audio_codec": quality.new_breakdown.get(
                                "audio_codec", "?"
                            ),
                        }
                    )
                else:
                    # Fallback : extraire les infos via mediainfo
                    try:
                        best_existing = (
                            max(
                                duplicate_match.existing_files,
                                key=lambda f: f.size_bytes,
                            )
                            if duplicate_match.existing_files
                            else None
                        )
                        if best_existing:
                            existing_info = await asyncio.to_thread(
                                transferer._get_file_info, best_existing.path
                            )
                            progress.conflict_data.update(
                                {
                                    "existing_resolution": existing_info.resolution
                                    or "?",
                                    "existing_video_codec": existing_info.video_codec
                                    or "?",
                                    "existing_audio_codec": existing_info.audio_codec
                                    or "?",
                                }
                            )
                        new_info = await asyncio.to_thread(
                            transferer._get_file_info, source
                        )
                        progress.conflict_data.update(
                            {
                                "new_resolution": new_info.resolution or "?",
                                "new_video_codec": new_info.video_codec or "?",
                                "new_audio_codec": new_info.audio_codec or "?",
                            }
                        )
                    except Exception:
                        pass

                progress.message = (
                    f"Doublon détecté : {display_name} — en attente de résolution"
                )
                choice = await _wait_for_choice(progress, display_name)

                if choice in ("keep_old", "keep_old_trash"):
                    progress.conflicts_resolved += 1
                    await asyncio.to_thread(
                        _maybe_trash_source, transfer, choice, settings, dry_run
                    )
                    settled.append(transfer)
                    suffix = (
                        " + source en corbeille" if choice == "keep_old_trash" else ""
                    )
                    progress.message = (
                        f"Doublon résolu : ancien conservé{suffix} pour {display_name}"
                    )
                    await asyncio.sleep(0.1)
                    return

                elif choice == "keep_new":
                    if dry_run:
                        progress.transferred += 1
                        _record_transfer(
                            transfer, display_name, destination, symlink_dest
                        )
                        progress.message = f"[Simulation] Remplacement : {display_name}"
                    else:
                        # Sandbox : sandboxer l'épisode spécifique (séries)
                        # ou le dossier entier (films)
                        ep_key = _extract_episode_key(transfer)
                        sandbox_key = f"{duplicate_match.existing_dir}|{ep_key or '*'}"
                        sandbox_ok = True
                        if sandbox_key not in _moved_to_sandbox:
                            try:
                                sandbox_dir = _get_sandbox_dir(settings)
                                sandbox_ok = await asyncio.to_thread(
                                    _sandbox_existing,
                                    duplicate_match.existing_dir,
                                    sandbox_dir,
                                    storage_dir,
                                    video_dir,
                                    episode_key=ep_key,
                                )
                            except Exception as e:
                                logger.warning(
                                    "Échec sandbox {} : {}",
                                    duplicate_match.existing_dir,
                                    e,
                                )
                                sandbox_ok = False
                            if sandbox_ok:
                                _moved_to_sandbox.add(sandbox_key)
                        if not sandbox_ok:
                            progress.errors += 1
                            progress.error_files.append(
                                f"{display_name} (remplacement non effectué : ancien conservé, sandbox bloqué)"
                            )
                            progress.message = f"Remplacement bloqué (ancien conservé) : {display_name}"
                            progress.conflicts_resolved += 1
                            return
                        # Transférer le nouveau normalement
                        try:
                            result = await asyncio.to_thread(
                                transferer.transfer_file,
                                source,
                                destination,
                                create_symlink=True,
                                symlink_destination=symlink_dest,
                            )
                            if result.success:
                                progress.transferred += 1
                                _record_transfer(
                                    transfer, display_name, destination, symlink_dest
                                )
                            else:
                                progress.errors += 1
                                progress.error_files.append(display_name)
                        except Exception as e:
                            logger.warning("Erreur transfert {}: {}", source_name, e)
                            progress.errors += 1
                            progress.error_files.append(display_name)
                    progress.conflicts_resolved += 1
                    return

                elif choice == "keep_both":
                    # Film : l'existant reste en place, le nouveau devient une
                    # version supplémentaire de la fiche. Série : l'existant
                    # est isolé dans le sandbox (comportement historique).
                    if not transfer.get("is_series"):
                        transfer["movie_version"] = True
                    elif not dry_run:
                        ep_key = _extract_episode_key(transfer)
                        sandbox_key = f"{duplicate_match.existing_dir}|{ep_key or '*'}"
                        sandbox_ok = True
                        if sandbox_key not in _moved_to_sandbox:
                            try:
                                sandbox_dir = _get_sandbox_dir(settings)
                                sandbox_ok = await asyncio.to_thread(
                                    _sandbox_existing,
                                    duplicate_match.existing_dir,
                                    sandbox_dir,
                                    storage_dir,
                                    video_dir,
                                    episode_key=ep_key,
                                )
                                if sandbox_ok:
                                    _moved_to_sandbox.add(sandbox_key)
                            except Exception as e:
                                logger.warning(
                                    "Erreur sandbox {} : {}",
                                    duplicate_match.existing_dir,
                                    e,
                                )
                                sandbox_ok = False
                        if not sandbox_ok:
                            progress.errors += 1
                            progress.error_files.append(
                                f"{display_name} (remplacement non effectué : ancien conservé, sandbox bloqué)"
                            )
                            progress.message = f"Remplacement bloqué (ancien conservé) : {display_name}"
                            progress.conflicts_resolved += 1
                            return
                    # Le nouveau sera transféré normalement ci-dessous
                    progress.conflicts_resolved += 1

                else:
                    progress.conflicts_resolved += 1
                    progress.message = f"Doublon passé : {display_name}"
                    await asyncio.sleep(0.1)
                    return

            # Vérifier les conflits de fichier (hash)
            conflict = await asyncio.to_thread(
                transferer.check_conflict, source, destination
            )

            if (
                conflict
                and transfer.get("movie_version")
                and conflict.conflict_type != ConflictType.DUPLICATE
            ):
                # « Garder les deux » déjà choisi : un nom libre, sans redemander
                destination, symlink_dest = _free_names(destination, symlink_dest)
                transfer["destination"] = destination
                transfer["symlink_destination"] = symlink_dest
                conflict = None

            if conflict:
                if conflict.conflict_type == ConflictType.DUPLICATE:
                    progress.duplicates_ignored += 1
                    progress.duplicate_files.append(display_name)
                    settled.append(transfer)
                    progress.message = (
                        f"[Simulation] Doublon : {display_name}"
                        if dry_run
                        else f"Doublon ignoré : {display_name}"
                    )
                    await asyncio.sleep(0.1)
                    return

                elif conflict.conflict_type in (
                    ConflictType.NAME_COLLISION,
                    ConflictType.SIMILAR_CONTENT,
                ):
                    existing_path = conflict.existing_path
                    existing_size = (
                        existing_path.stat().st_size if existing_path.exists() else 0
                    )
                    new_size = source.stat().st_size if source.exists() else 0

                    progress.conflict_event.clear()
                    progress.conflict_pending = True
                    progress.conflict_data = {
                        "type": conflict.conflict_type.value,
                        "filename": display_name,
                        "existing_path": str(existing_path),
                        "existing_name": existing_path.name,
                        "existing_size": _format_size(existing_size),
                        "new_name": display_name,
                        "new_size": _format_size(new_size),
                        "transfer_index": i,
                    }

                    try:
                        existing_info = await asyncio.to_thread(
                            transferer._get_file_info, existing_path
                        )
                        new_info = await asyncio.to_thread(
                            transferer._get_file_info, source
                        )
                        progress.conflict_data.update(
                            {
                                "existing_resolution": existing_info.resolution or "?",
                                "existing_video_codec": existing_info.video_codec
                                or "?",
                                "existing_audio_codec": existing_info.audio_codec
                                or "?",
                                "new_resolution": new_info.resolution or "?",
                                "new_video_codec": new_info.video_codec or "?",
                                "new_audio_codec": new_info.audio_codec or "?",
                            }
                        )
                    except Exception:
                        progress.conflict_data.update(
                            {
                                "existing_resolution": "?",
                                "existing_video_codec": "?",
                                "existing_audio_codec": "?",
                                "new_resolution": "?",
                                "new_video_codec": "?",
                                "new_audio_codec": "?",
                            }
                        )

                    progress.message = (
                        f"Conflit : {display_name} — en attente de résolution"
                    )
                    choice = await _wait_for_choice(progress, display_name)

                    if choice in ("keep_old", "keep_old_trash"):
                        progress.conflicts_resolved += 1
                        settled.append(transfer)
                        await asyncio.to_thread(
                            _maybe_trash_source, transfer, choice, settings, dry_run
                        )
                        suffix = (
                            " + source en corbeille"
                            if choice == "keep_old_trash"
                            else ""
                        )
                        progress.message = (
                            f"Conflit résolu : ancien conservé{suffix} "
                            f"pour {display_name}"
                        )
                        await asyncio.sleep(0.1)
                        return

                    elif choice == "keep_new":
                        if dry_run:
                            progress.transferred += 1
                            _record_transfer(
                                transfer, display_name, destination, symlink_dest
                            )
                            progress.message = (
                                f"[Simulation] Remplacement : {display_name}"
                            )
                        else:
                            try:
                                trash_dir = _get_trash_dir(settings)
                                await asyncio.to_thread(
                                    transferer.move_to_staging, existing_path, trash_dir
                                )
                                result = await asyncio.to_thread(
                                    transferer.transfer_file,
                                    source,
                                    destination,
                                    create_symlink=True,
                                    symlink_destination=symlink_dest,
                                )
                                if result.success:
                                    progress.transferred += 1
                                    _record_transfer(
                                        transfer,
                                        display_name,
                                        destination,
                                        symlink_dest,
                                    )
                                else:
                                    if result.conflict:
                                        err = (
                                            f"Conflit {result.conflict.conflict_type.value} "
                                            f"avec {result.conflict.existing_path}"
                                        )
                                    else:
                                        err = result.error or "Erreur inconnue"
                                    logger.warning(
                                        "Échec transfert (SSE) {}: {}",
                                        source_name,
                                        err,
                                    )
                                    progress.errors += 1
                                    progress.error_files.append(
                                        f"{display_name} ({err})"
                                    )
                            except Exception as e:
                                logger.warning(
                                    "Erreur transfert {}: {}", source_name, e
                                )
                                progress.errors += 1
                                progress.error_files.append(f"{display_name} ({e})")
                        progress.conflicts_resolved += 1
                        return

                    elif choice == "keep_both":
                        destination, symlink_dest = _free_names(
                            destination, symlink_dest
                        )
                        # La fiche est enregistrée d'après le dict du transfert :
                        # sans ces chemins, elle pointerait sur l'ancien fichier.
                        transfer["destination"] = destination
                        transfer["symlink_destination"] = symlink_dest
                        if not transfer.get("is_series"):
                            transfer["movie_version"] = True
                        progress.conflicts_resolved += 1

                    else:
                        progress.conflicts_resolved += 1
                        progress.message = f"Conflit passé : {display_name}"
                        await asyncio.sleep(0.1)
                        return

            # Transfert normal (pas de conflit ou conflit résolu avec keep_both)
            if dry_run:
                progress.transferred += 1
                _record_transfer(transfer, display_name, destination, symlink_dest)
                progress.message = f"[Simulation] {display_name} → OK"
                await asyncio.sleep(0.15)
            else:
                try:
                    result = await asyncio.to_thread(
                        transferer.transfer_file,
                        source,
                        destination,
                        create_symlink=True,
                        symlink_destination=symlink_dest,
                    )
                    if result.success:
                        progress.transferred += 1
                        _record_transfer(
                            transfer, display_name, destination, symlink_dest
                        )
                        progress.message = f"Transféré : {display_name}"
                    else:
                        if result.conflict:
                            error_msg = (
                                f"Conflit {result.conflict.conflict_type.value} "
                                f"avec {result.conflict.existing_path}"
                            )
                        else:
                            error_msg = result.error or "Erreur inconnue"
                        logger.warning("Échec transfert {}: {}", source_name, error_msg)
                        progress.errors += 1
                        progress.error_files.append(f"{display_name} ({error_msg})")
                except Exception as e:
                    logger.exception("Erreur transfert {}: {}", source_name, e)
                    progress.errors += 1
                    progress.error_files.append(display_name)

        for i, transfer in enumerate(transfers):
            if progress.stop_requested:
                break
            try:
                await _transfer_one(i, transfer)
            except Exception as e:
                # Un fichier en échec n'arrête pas le lot : les fiches des
                # fichiers déjà rangés doivent être enregistrées.
                name = transfer.get("new_filename") or Path(transfer["source"]).name
                logger.exception("Erreur pendant le rangement de {} : {}", name, e)
                progress.errors += 1
                progress.error_files.append(f"{name} ({e})")
                progress.conflict_pending = False
                progress.conflict_data = None
                progress.conflict_event.set()

            # Laisser respirer l'event loop
            if i % 2 == 0:
                await asyncio.sleep(0)

        # Enregistrer les fiches des fichiers effectivement rangés : aucune
        # fiche n'existe avant que son fichier soit en place.
        if not dry_run:
            from src.services.transfer_persistence import persist_transfers

            try:
                session = container.session()
                try:
                    series_ids, failures = await asyncio.to_thread(
                        persist_transfers, session, transferred
                    )
                finally:
                    session.close()
            except Exception as e:
                # Base inaccessible : les fichiers sont en place, le dire pour chacun
                logger.exception("Enregistrement des fiches impossible : {}", e)
                series_ids = set()
                failures = [(t.get("new_filename", ""), str(e)) for t in transferred]
            for name, error in failures:
                progress.errors += 1
                progress.error_files.append(
                    f"{name} (transféré, fiche non créée : {error})"
                )

            # Recalcul de la complétude des séries touchées (verdict à jour).
            if series_ids:
                from src.services.completeness.recompute import (
                    recompute_completeness_for_series,
                )

                session = container.session()
                try:
                    await recompute_completeness_for_series(
                        session, container.tvdb_client(), series_ids
                    )
                except Exception as e:
                    logger.warning("Recalcul complétude post-transfert échoué : {}", e)
                finally:
                    session.close()

            _clear_settled_pendings(container, settled)

        progress.message = "Simulation terminée" if dry_run else "Transfert terminé"
        progress.complete = True

        # Log de transfert pour traçabilité
        if not dry_run and progress.transferred_details:
            _write_transfer_log(progress.transferred_details, storage_dir)

    except Exception as e:
        logger.exception("Erreur lors du transfert web: {}", e)
        progress.error = str(e)
        progress.complete = True


# ═══════════════════════════════════════
# Routes
# ═══════════════════════════════════════


@router.get("/")
async def transfer_index():
    """Ancienne page Transfert : remplacée par l'écran Import."""
    return RedirectResponse(url="/import", status_code=303)


async def _prepare_batch_async(
    container,
    validated_list: list,
    progress: BatchPrepareProgress,
    app_state,
) -> None:
    """Prépare le batch en arrière-plan avec callback de progression."""
    from io import StringIO

    from rich.console import Console as RichConsole

    from src.adapters.cli.batch_builder import build_transfers_batch

    silent_console = RichConsole(file=StringIO(), quiet=True)
    import src.adapters.cli.batch_builder as bb

    original_console = bb.console
    bb.console = silent_console

    try:
        settings = container.config()
        storage_dir = settings.storage_dir
        video_dir = settings.video_dir

        def _on_progress(current: int, total: int, filename: str) -> None:
            progress.current = current
            progress.total = total
            progress.filename = filename
            progress.message = f"Préparation : {filename}"

        skipped: dict[str, str] = {}
        transfers = await build_transfers_batch(
            validated_list,
            container,
            storage_dir,
            video_dir,
            on_progress=_on_progress,
            skipped=skipped,
        )

        # Reporter les doublons déjà tranchés (clé titre + année, comme
        # resolve-duplicate) : un lot reconstruit ne les redemande pas.
        _carry_duplicate_resolutions(
            getattr(app_state, "transfer_batch", None), transfers
        )

        # Stocker les résultats
        app_state.transfer_batch = transfers
        app_state.transfer_batch_skipped = skipped
        app_state.transfer_storage_dir = storage_dir
        app_state.transfer_video_dir = video_dir

        progress.message = "Préparation terminée"
        progress.complete = True

    except Exception as e:
        logger.exception("Erreur préparation batch: {}", e)
        progress.error = str(e)
        progress.complete = True
    finally:
        bb.console = original_console


def _duplicate_key(transfer: dict) -> str:
    return f"{transfer.get('title', '')}|{transfer.get('year') or ''}"


def _carry_duplicate_resolutions(old: Optional[list], new: list[dict]) -> None:
    """Reporte sur ``new`` les résolutions de doublon posées sur ``old``."""
    resolutions = {
        _duplicate_key(t): t["duplicate_resolution"]
        for t in old or []
        if t.get("duplicate_resolution")
    }
    for t in new:
        choice = resolutions.get(_duplicate_key(t))
        if t.get("has_duplicate") and choice and not t.get("duplicate_resolution"):
            t["duplicate_resolution"] = choice


def mark_batch_stale(app_state) -> None:
    """Signale que le lot préparé ne reflète plus les choix en base."""
    app_state.transfer_batch_stale = True


_BUSY = (
    ("transfer_progress", "Un rangement est déjà en cours."),
    ("workflow_progress", "Un scan est en cours : attends sa fin."),
    ("split_progress", "Une fusion est en cours : attends sa fin."),
)


def busy_message(app_state, ignore: tuple[str, ...] = ()) -> str:
    """Message si un rangement, un scan ou une fusion tourne, sinon chaîne vide."""
    for name, message in _BUSY:
        running = getattr(app_state, name, None)
        if name not in ignore and running is not None and not running.complete:
            return message
    return ""


def ensure_batch_fresh(app_state, container) -> Optional[asyncio.Task]:
    """
    Reconstruit le lot en arrière-plan s'il est absent ou périmé.

    Une seule reconstruction à la fois : si une est en cours, elle est
    renvoyée telle quelle. Un lot marqué périmé pendant qu'elle tourne
    sera reconstruit à l'appel suivant. Rien n'est lancé pendant un
    rangement, un scan ou une fusion.

    Returns:
        La tâche de reconstruction (en cours ou lancée), ou None si le lot
        est à jour.
    """
    task = getattr(app_state, "batch_prepare_task", None)
    if task is not None and not task.done():
        return task
    # Pas de reconstruction pendant un rangement (fichiers en mouvement), un
    # scan ou une fusion (la file de validation change sous nos pieds)
    if busy_message(app_state):
        return None
    is_stale = getattr(app_state, "transfer_batch_stale", False)
    if getattr(app_state, "transfer_batch", None) is not None and not is_stale:
        return None
    # Après un échec, pas de nouvel essai à chaque rafraîchissement : on
    # attend qu'un choix, un scan ou un rangement périme le lot.
    last = getattr(app_state, "batch_prepare_progress", None)
    if not is_stale and getattr(last, "error", None):
        return None

    app_state.transfer_batch_stale = False
    validated_list = container.validation_service().list_validated()
    progress = BatchPrepareProgress()
    progress.total = len(validated_list)
    app_state.batch_prepare_progress = progress
    task = asyncio.create_task(
        _prepare_batch_async(container, validated_list, progress, app_state)
    )
    app_state.batch_prepare_task = task
    return task


@router.get("/progress")
async def transfer_progress_sse(request: Request):
    """SSE endpoint pour le suivi de progression du transfert."""
    progress = getattr(request.app.state, "transfer_progress", None)

    async def event_stream():
        if progress is None:
            yield 'event: error\ndata: {"message": "Aucun transfert en cours"}\n\n'
            return

        last_sent = ""
        while not progress.complete:
            if await request.is_disconnected():
                return
            # Conflit en attente ?
            if progress.conflict_pending and progress.conflict_data:
                conflict_json = json.dumps(progress.conflict_data, ensure_ascii=False)
                yield f"event: conflict\ndata: {conflict_json}\n\n"
                # Attendre que le conflit soit résolu avant de continuer
                while not progress.conflict_event.is_set():
                    if await request.is_disconnected():
                        return
                    try:
                        await asyncio.wait_for(progress.conflict_event.wait(), 2)
                    except asyncio.TimeoutError:
                        yield ": attente\n\n"
                # Petit délai pour laisser le temps au front de se mettre à jour
                await asyncio.sleep(0.3)
                continue

            # Progression normale
            data = json.dumps(
                {
                    "current": progress.current,
                    "total": progress.total,
                    "filename": progress.filename,
                    "message": progress.message,
                    "transferred": progress.transferred,
                    "duplicates": progress.duplicates_ignored,
                },
                ensure_ascii=False,
            )

            if data != last_sent:
                yield f"event: progress\ndata: {data}\n\n"
                last_sent = data

            await asyncio.sleep(0.4)

        # Envoyer le dernier état de progression (compteur final)
        final_progress = json.dumps(
            {
                "current": progress.total,
                "total": progress.total,
                "filename": "",
                "message": progress.message,
                "transferred": progress.transferred,
                "duplicates": progress.duplicates_ignored,
            },
            ensure_ascii=False,
        )
        yield f"event: progress\ndata: {final_progress}\n\n"
        await asyncio.sleep(0.2)

        # Résultat final
        if progress.error:
            error_data = json.dumps({"message": progress.error}, ensure_ascii=False)
            yield f"event: error\ndata: {error_data}\n\n"
        else:
            complete_data = json.dumps(
                {
                    "transferred": progress.transferred,
                    "duplicates_ignored": progress.duplicates_ignored,
                    "conflicts_resolved": progress.conflicts_resolved,
                    "errors": progress.errors,
                    "transferred_files": progress.transferred_files,
                    "transferred_details": progress.transferred_details,
                    "duplicate_files": progress.duplicate_files,
                    "error_files": progress.error_files,
                },
                ensure_ascii=False,
            )
            yield f"event: complete\ndata: {complete_data}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _drop_from_batch(app_state, pending_ids: set[str]) -> None:
    """Retire du batch préparé les éléments renvoyés en validation.

    La préparation n'écrit rien en base : il n'y a aucune fiche à défaire.
    """
    transfers = getattr(app_state, "transfer_batch", None)
    if transfers:
        app_state.transfer_batch = [
            t for t in transfers if t["pending"].id not in pending_ids
        ]


def send_back_pending(app_state, validation_service, pending) -> set[str]:
    """
    Renvoie un fichier validé en arbitrage et le retire du lot préparé.

    Pour une série : renvoie aussi tous les épisodes validés avec le même
    candidat (cascade inverse de _auto_validate_series_episodes).

    Returns:
        Les identifiants renvoyés en arbitrage.
    """

    def _selected_ref(entry) -> tuple:
        """(source, id) retenus : TMDB et TVDB ont des numéros en commun."""
        selected = next(
            (
                c
                for c in parse_candidates(entry.candidates)
                if c.id == entry.selected_candidate_id
            ),
            None,
        )
        return (selected.source if selected else None, entry.selected_candidate_id)

    candidate = _selected_ref(pending)
    validation_service.reset_to_pending(pending)
    sent_back_ids = {pending.id}
    if candidate[1]:
        for other in validation_service.list_validated():
            if other.id != pending.id and _selected_ref(other) == candidate:
                validation_service.reset_to_pending(other)
                sent_back_ids.add(other.id)
    _drop_from_batch(app_state, sent_back_ids)
    return sent_back_ids


def resolve_duplicate_in_batch(
    transfers: list[dict], title: str, year: str, choice: str
) -> int:
    """Pose la résolution sur tous les doublons de même titre + année."""
    resolved_count = 0
    for t in transfers:
        if (
            t.get("has_duplicate")
            and t.get("title", "") == title
            and str(t.get("year", "") or "") == str(year or "")
        ):
            t["duplicate_resolution"] = choice
            resolved_count += 1
    return resolved_count


@router.post("/resolve-conflict", response_class=HTMLResponse)
async def resolve_conflict(
    request: Request,
    choice: DuplicateChoice = Form(...),
):
    """Résout un conflit en attente."""
    from ..deps import master_only

    if (denied := master_only(request)) is not None:
        return denied
    progress = getattr(request.app.state, "transfer_progress", None)

    if progress is None or not progress.conflict_pending:
        return HTMLResponse(
            '<div class="action-msg action-warning">Aucun conflit en attente.</div>'
        )

    # Enregistrer le choix et débloquer le transfert
    progress.conflict_choice = choice
    progress.conflict_event.set()

    return HTMLResponse(
        '<div class="action-msg action-success">'
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        'width="18" height="18"><polyline points="20 6 9 17 4 12"/></svg>'
        "Conflit résolu, transfert en cours…"
        "</div>"
    )
