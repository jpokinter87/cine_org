"""
Modèle de l'écran Import : classe chaque fichier par statut affiché.

Fonction pure : elle ne lit que ce qu'on lui passe (validations en attente,
validations validées, lot préparé en mémoire, téléchargements inachevés) et
n'écrit rien. La base reste la source de vérité des choix ; le lot préparé
n'est qu'un cache.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from src.core.entities.video import PendingValidation
from src.utils.helpers import parse_candidates

_SEASON_RE = re.compile(r"[Ss](\d{1,2})[Ee]\d{1,3}")


@dataclass
class ImportItem:
    """Un fichier de l'écran Import."""

    pending_id: str
    filename: str
    status: str  # arbitrate | duplicate | ready | preparing
    title: str = ""
    year: Optional[int] = None
    score: float = 0.0
    destination: str = ""  # dossier de destination relatif à storage
    new_filename: str = ""
    transfer: Optional[dict] = None


@dataclass
class ImportGroup:
    """Fichiers regroupés : un film seul, ou une saison de série."""

    label: str
    items: list[ImportItem] = field(default_factory=list)

    @property
    def count_label(self) -> str:
        """« 3 ép. » pour une saison, « 2 fichiers » pour un film en plusieurs."""
        episodes = any(_season(i.filename) is not None for i in self.items)
        return f"{len(self.items)} {'ép.' if episodes else 'fichiers'}"


@dataclass
class ImportView:
    """Vue complète de l'écran Import."""

    to_arbitrate: list[ImportGroup]
    duplicates: list[ImportGroup]
    ready: list[ImportGroup]
    preparing: list[ImportGroup]
    downloading: list[str]
    ready_transfers: list[dict]

    @property
    def counts(self) -> dict[str, int]:
        """Nombre de fichiers par statut."""
        return {
            "arbitrate": _count(self.to_arbitrate),
            "duplicate": _count(self.duplicates),
            "ready": _count(self.ready),
            "preparing": _count(self.preparing),
            "downloading": len(self.downloading),
        }


def _count(groups: list[ImportGroup]) -> int:
    return sum(len(g.items) for g in groups)


def _filename(pending: PendingValidation) -> str:
    vf = pending.video_file
    if not vf:
        return ""
    return vf.filename or (vf.path.name if vf.path else "")


def _selected(pending: PendingValidation):
    """Candidat retenu (sélectionné, sinon le meilleur)."""
    candidates = parse_candidates(pending.candidates)
    for c in candidates:
        if c.id == pending.selected_candidate_id:
            return c
    return candidates[0] if candidates else None


def _season(filename: str) -> Optional[int]:
    m = _SEASON_RE.search(filename)
    return int(m.group(1)) if m else None


def _label(
    title: str,
    year: Optional[int],
    season: Optional[int],
    filename: str,
    identified: bool = False,
) -> str:
    """
    Libellé de groupe : « Titre (année) · Saison N » pour un épisode,
    « Titre (année) » pour un film identifié, sinon le nom du fichier.
    """
    if not title or (season is None and not identified):
        return filename
    name = f"{title} ({year})" if year else title
    return name if season is None else f"{name} · Saison {season}"


def _group(entries: list[tuple[str, ImportItem]]) -> list[ImportGroup]:
    """Regroupe par libellé en gardant l'ordre de première apparition."""
    groups: dict[str, ImportGroup] = {}
    for label, item in entries:
        groups.setdefault(label, ImportGroup(label=label)).items.append(item)
    for g in groups.values():
        g.items.sort(key=lambda i: i.filename)
    return sorted(groups.values(), key=lambda g: g.label.lower())


def _relative_dir(dest: Optional[Path], storage_dir: Path) -> str:
    if not dest:
        return ""
    try:
        return str(Path(dest).parent.relative_to(storage_dir))
    except ValueError:
        return str(Path(dest).parent)


def build_import_view(
    pendings: list[PendingValidation],
    validated: list[PendingValidation],
    batch: Optional[list[dict]],
    incomplete_files: list[str],
    storage_dir: Path,
) -> ImportView:
    """
    Classe les fichiers de l'écran Import par statut.

    Args:
        pendings: Validations en attente (statut PENDING) : à arbitrer.
        validated: Validations validées (statut VALIDATED).
        batch: Lot préparé en mémoire (``None`` s'il n'existe pas encore).
        incomplete_files: Téléchargements inachevés du dernier scan (« nom — motif »).
        storage_dir: Racine de stockage, pour les destinations relatives.

    Returns:
        La vue, avec la liste des transferts prêts à ranger.
    """
    arbitrate: list[tuple[str, ImportItem]] = []
    for p in pendings:
        fn = _filename(p)
        best = _selected(p)
        title = best.title if best else ""
        year = best.year if best else None
        item = ImportItem(
            pending_id=p.id or "",
            filename=fn,
            status="arbitrate",
            title=title,
            year=year,
            score=best.score if best else 0.0,
        )
        arbitrate.append((_label(title, year, _season(fn), fn), item))

    validated_by_id = {v.id: v for v in validated}
    in_batch: set[str] = set()
    duplicates: list[tuple[str, ImportItem]] = []
    ready: list[tuple[str, ImportItem]] = []
    ready_transfers: list[dict] = []

    for t in batch or []:
        pending = t.get("pending")
        if pending is None or pending.id not in validated_by_id:
            continue
        in_batch.add(pending.id)
        fn = _filename(pending)
        best = _selected(pending)
        unresolved = bool(t.get("has_duplicate")) and not t.get("duplicate_resolution")
        item = ImportItem(
            pending_id=pending.id,
            filename=fn,
            status="duplicate" if unresolved else "ready",
            title=t.get("title", ""),
            year=t.get("year"),
            score=best.score if best else 0.0,
            destination=_relative_dir(t.get("destination"), storage_dir),
            new_filename=t.get("new_filename", ""),
            transfer=t,
        )
        if t.get("is_series"):
            label = _label(item.title, item.year, t.get("season_num"), fn)
        else:
            # Film identifié : on l'affiche par son titre, plus par son nom brut
            label = _label(item.title, item.year, None, fn, identified=True)
        if unresolved:
            duplicates.append((label, item))
        else:
            ready.append((label, item))
            ready_transfers.append(t)

    preparing: list[tuple[str, ImportItem]] = []
    for v in validated:
        if v.id in in_batch:
            continue
        fn = _filename(v)
        best = _selected(v)
        title = best.title if best else ""
        year = best.year if best else None
        item = ImportItem(
            pending_id=v.id or "",
            filename=fn,
            status="preparing",
            title=title,
            year=year,
            score=best.score if best else 0.0,
        )
        preparing.append((_label(title, year, _season(fn), fn), item))

    return ImportView(
        to_arbitrate=_group(arbitrate),
        duplicates=_group(duplicates),
        ready=_group(ready),
        preparing=_group(preparing),
        downloading=list(incomplete_files),
        ready_transfers=ready_transfers,
    )
