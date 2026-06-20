"""Dédoublonnage des dossiers de séries résiduels.

Résidus typiques d'un changement de convention de nommage (ajout systématique
de l'année `(AAAA)` au dossier de série) : un ancien dossier sans année coexiste
avec le dossier complet avec année. Ce service détecte et retire ces résidus
dans les trois zones — stockage (fichiers réels), video (symlinks) et base —
en garantissant l'absence de perte.

Règles de sécurité (cf. tests) :
- Une seule année réelle dans le groupe = ancre d'identité requise.
  * 0 année → SKIP_NOYEAR (pas d'ancre, revue manuelle)
  * ≥2 années distinctes → SKIP_REMAKE (séries différentes, on garde tout)
- Le keeper porte TOUJOURS l'année (jamais un dossier sans année), pour ne pas
  supprimer un remake distinct dont les SxxExx coïncident (ex. Dark Matter 2024).
- Un dossier n'est retirable que si ses épisodes ⊆ keeper (aucune perte) ;
  sinon il est signalé (FLAG) pour fusion manuelle.
- Doublons de même année : on garde les fichiers les plus récents.

Méthode de retrait : les dossiers stockage sont déplacés vers le sandbox
(`anciennes_versions/`, réversible) ; les dossiers video (symlinks) sont
supprimés ; les lignes DB résiduelles (épisodes + série orpheline) sont purgées.
Un manifeste JSON est écrit dans le sandbox pour traçabilité.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from loguru import logger
from sqlmodel import Session, select

from src.infrastructure.persistence.models import EpisodeModel
from src.services.duplicate_detector import _extract_title_year, _normalize_title
from src.utils.constants import VIDEO_EXTENSIONS

_EP_RE = re.compile(r"S(\d+)E(\d+)", re.IGNORECASE)


@dataclass
class FolderInfo:
    """Dossier de série candidat, avec ses métadonnées de contenu."""

    path: Path
    year: Optional[int]
    episodes: set[str]
    n_videos: int
    newest: float  # timestamp du fichier le plus récent (0 si vide)

    @property
    def date_str(self) -> str:
        return (
            datetime.fromtimestamp(self.newest).strftime("%Y-%m-%d")
            if self.newest
            else "—"
        )


@dataclass
class GroupDecision:
    """Décision pour un groupe de dossiers partageant un titre normalisé."""

    title: str
    status: str  # CLEAN | PARTIAL_FLAG | SKIP_REMAKE | SKIP_NOYEAR
    keeper: Optional[FolderInfo]
    removable: list[FolderInfo] = field(default_factory=list)
    flagged: list[FolderInfo] = field(default_factory=list)


@dataclass
class DedupPlan:
    """Plan de consolidation (zone video uniquement)."""

    video: list[GroupDecision] = field(default_factory=list)

    @property
    def video_removable(self) -> list[FolderInfo]:
        return [f for d in self.video for f in d.removable]


def decide_group(title: str, folders: list[FolderInfo]) -> GroupDecision:
    """Décide quoi garder/retirer/signaler pour un groupe de dossiers (logique pure)."""
    years = {f.year for f in folders if f.year is not None}
    if not years:
        return GroupDecision(title, "SKIP_NOYEAR", None, flagged=list(folders))
    if len(years) >= 2:
        return GroupDecision(title, "SKIP_REMAKE", None, flagged=list(folders))

    yeared = [f for f in folders if f.year is not None]
    yearless = [f for f in folders if f.year is None]
    # keeper : le plus complet, puis le plus récent, puis chemin alphabétique
    keeper = sorted(
        yeared, key=lambda f: (-len(f.episodes), -f.newest, str(f.path))
    )[0]

    removable: list[FolderInfo] = []
    flagged: list[FolderInfo] = []
    for f in yeared:
        if f is keeper:
            continue
        (removable if f.episodes <= keeper.episodes else flagged).append(f)
    for f in yearless:
        (removable if f.episodes <= keeper.episodes else flagged).append(f)

    status = "CLEAN" if not flagged else "PARTIAL_FLAG"
    return GroupDecision(title, status, keeper, removable, flagged)


class SeriesDeduplicator:
    """Consolide les séries éclatées dans la zone video (symlinks) — jamais le storage."""

    def __init__(self, storage_dir: Path, video_dir: Path, sandbox_dir: Path) -> None:
        self._storage_dir = storage_dir
        self._video_dir = video_dir
        self._sandbox_dir = sandbox_dir

    # ---- Construction du plan (lecture seule) ----------------------------

    def _scan_folder(self, folder: Path) -> FolderInfo:
        episodes: set[str] = set()
        n_videos = 0
        newest = 0.0
        for f in folder.rglob("*"):
            if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS:
                n_videos += 1
                try:
                    st = f.stat()
                    ts = getattr(st, "st_birthtime", None) or st.st_mtime
                    newest = max(newest, ts)
                except OSError:
                    pass
                m = _EP_RE.search(f.name)
                if m:
                    episodes.add(f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}")
        _, year = _extract_title_year(folder.name)
        return FolderInfo(folder, year, episodes, n_videos, newest)

    def _series_folders(self, root: Path) -> set[Path]:
        """Dossiers de série = parents d'un dossier 'Saison XX'."""
        out: set[Path] = set()
        if not root.exists():
            return out
        for saison in root.rglob("Saison *"):
            if saison.is_dir():
                out.add(saison.parent)
        return out

    def _scan_zone(self, root: Path) -> list[GroupDecision]:
        groups: dict[str, list[FolderInfo]] = defaultdict(list)
        for folder in self._series_folders(root):
            info = self._scan_folder(folder)
            key = _normalize_title(_extract_title_year(folder.name)[0])
            groups[key].append(info)
        decisions = []
        for key, folders in groups.items():
            if len(folders) > 1:
                decisions.append(decide_group(key, folders))
        return decisions

    def build_plan(self) -> DedupPlan:
        # Zone video (symlinks) UNIQUEMENT : le storage peut être éclaté / mal
        # rangé sans conséquence tant que les symlinks présentent une série
        # cohérente. On ne scanne ni ne modifie jamais le storage.
        return DedupPlan(video=self._scan_zone(self._video_dir / "Series"))

    # ---- Exécution (consolidation video) ---------------------------------

    def execute(
        self, plan: DedupPlan, session: Session, dry_run: bool = True
    ) -> ConsolidationResult:
        """Consolide chaque série éclatée dans son dossier « Titre (Année) ».

        Zone video + base UNIQUEMENT ; le storage n'est jamais modifié. Pour
        chaque groupe en doublon (CLEAN ou PARTIAL_FLAG), les symlinks des
        dossiers annexes sont reversés dans le dossier portant l'année (épisode
        déjà présent → dédupliqué, sinon déplacé), puis le dossier vidé est
        supprimé et `symlink_path` mis à jour en base. Un manifeste JSON est écrit.
        """
        res = ConsolidationResult()
        manifest: dict = {"timestamp": datetime.now().isoformat(), "groups": []}

        for d in plan.video:
            if d.status not in ("PARTIAL_FLAG", "CLEAN"):
                continue
            keeper = d.keeper
            if keeper is None or keeper.year is None:
                continue  # sécurité : un keeper portant l'année est requis
            sources = [*d.removable, *d.flagged]
            for src in sources:
                r = consolidate_into_year_folder(
                    keeper.path, src.path, keeper.year, session, dry_run
                )
                res.moved += r.moved
                res.deduped += r.deduped
                res.renamed += r.renamed
                res.db_updated += r.db_updated
                res.errors += r.errors
            manifest["groups"].append(
                {
                    "title": d.title,
                    "keeper": str(keeper.path),
                    "year": keeper.year,
                    "sources": [str(s.path) for s in sources],
                }
            )

        if not dry_run and manifest["groups"]:
            self._sandbox_dir.mkdir(parents=True, exist_ok=True)
            mpath = (
                self._sandbox_dir
                / f"dedup_consolidate_{datetime.now():%Y%m%d_%H%M%S}.json"
            )
            mpath.write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
            res.manifest_path = mpath
            logger.info("Manifeste de consolidation écrit : {}", mpath)

        return res


# ---------------------------------------------------------------------------
# Consolidation d'une série éclatée sur deux dossiers video (zone symlinks)
# ---------------------------------------------------------------------------

_TITLE_SPLIT_RE = re.compile(r"^(?P<title>.+?) - (?P<rest>S\d{1,2}E\d{1,2}.*)$", re.IGNORECASE)


@dataclass
class ConsolidationResult:
    """Résultat d'une consolidation / purge de versions."""

    moved: int = 0
    deduped: int = 0
    renamed: int = 0
    db_updated: int = 0
    deleted_symlinks: int = 0
    deleted_storage: int = 0
    errors: list[str] = field(default_factory=list)
    manifest_path: Optional[Path] = None


def add_year_to_name(name: str, year: int) -> str:
    """Insère « (AAAA) » après le titre dans un nom d'épisode « Titre - SxxExx … ».

    Idempotent (ne double pas l'année) ; renvoie le nom inchangé s'il ne suit pas
    le motif attendu.
    """
    m = _TITLE_SPLIT_RE.match(name)
    if not m:
        return name
    title = m.group("title").rstrip()
    if title.endswith(f"({year})"):
        return name
    return f"{title} ({year}) - {m.group('rest')}"


def consolidate_into_year_folder(
    keeper_dir: Path,
    source_dir: Path,
    year: int,
    session: Session,
    dry_run: bool = True,
) -> ConsolidationResult:
    """Reverse les symlinks de source_dir dans keeper_dir (dossier « Titre (Année) »).

    Chaque symlink est déplacé dans la saison correspondante du keeper, renommé
    pour ajouter l'année au titre, et sa cible storage est préservée telle quelle.
    `EpisodeModel.symlink_path` est mis à jour. source_dir vidé est supprimé.
    Le storage n'est jamais modifié.
    """
    res = ConsolidationResult()
    for link in sorted(source_dir.rglob("*")):
        if not link.is_symlink():
            continue
        rel = link.relative_to(source_dir)  # <Saison XX>/<nom>
        new_name = add_year_to_name(link.name, year)
        dest = keeper_dir / rel.parent / new_name
        old_path, new_path = str(link), str(dest)

        if dest.exists() or dest.is_symlink():
            # Épisode déjà présent dans le keeper → résidu redondant : si le
            # keeper a déjà la ligne DB, on supprime celle du résidu ; sinon on
            # la repointe. Puis on retire le symlink résidu. (storage intact)
            keeper_tracked = bool(
                session.exec(
                    select(EpisodeModel).where(EpisodeModel.symlink_path == new_path)
                ).all()
            )
            for e in session.exec(
                select(EpisodeModel).where(EpisodeModel.symlink_path == old_path)
            ).all():
                if not dry_run:
                    if keeper_tracked:
                        session.delete(e)
                    else:
                        e.symlink_path = new_path
                        session.add(e)
                res.db_updated += 1
            if not dry_run:
                link.unlink()
            res.deduped += 1
            continue

        if new_name != link.name:
            res.renamed += 1
        target = os.readlink(link)
        if not dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, dest)
            link.unlink()
        res.moved += 1
        for e in session.exec(
            select(EpisodeModel).where(EpisodeModel.symlink_path == old_path)
        ).all():
            if not dry_run:
                e.symlink_path = new_path
                session.add(e)
            res.db_updated += 1

    if not dry_run:
        session.commit()
        remaining = [
            p for p in source_dir.rglob("*") if p.is_symlink() or p.is_file()
        ]
        if not remaining and source_dir.exists():
            shutil.rmtree(source_dir)
            logger.info("Dossier source vidé supprimé : {}", source_dir)
        elif remaining:
            res.errors.append(
                f"{len(remaining)} élément(s) restant(s) dans {source_dir}, non supprimé"
            )
    return res


def purge_version_duplicates(
    folder: Path,
    session: Session,
    keep_tag: str,
    drop_tag: str,
    dry_run: bool = True,
) -> ConsolidationResult:
    """Supprime les versions `drop_tag` quand une version `keep_tag` existe.

    Pour chaque symlink contenant `drop_tag` ayant un équivalent `keep_tag` dans
    le même dossier : supprime le symlink ET son fichier source storage, et
    repointe tout EpisodeModel concerné vers la version `keep_tag` (pas de perte
    d'épisode en base). ATTENTION : supprime des fichiers réels du storage.
    """
    res = ConsolidationResult()
    for link in sorted(folder.rglob("*")):
        if not link.is_symlink() or drop_tag not in link.name:
            continue
        keep_link = link.parent / link.name.replace(drop_tag, keep_tag)
        if not (keep_link.exists() or keep_link.is_symlink()):
            res.errors.append(f"pas de version {keep_tag} pour {link.name}, ignoré")
            continue
        target = os.readlink(link)
        storage_exists = Path(target).exists()
        keep_symlink_path = str(keep_link)
        keep_target = os.readlink(keep_link)
        for e in session.exec(
            select(EpisodeModel).where(EpisodeModel.symlink_path == str(link))
        ).all():
            if not dry_run:
                e.symlink_path = keep_symlink_path
                e.file_path = keep_target
                session.add(e)
            res.db_updated += 1
        if not dry_run:
            link.unlink()
            if storage_exists:
                Path(target).unlink()
        res.deleted_symlinks += 1
        if storage_exists:
            res.deleted_storage += 1
    if not dry_run:
        session.commit()
    return res
