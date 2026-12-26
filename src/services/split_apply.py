"""
Exécution d'un redécoupage de saison confirmé par l'utilisateur.

Fusionne les parties, puis renumérote toute la saison et la fait passer en
« validée ». Rien n'est rangé : le rangement reste une action distincte.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from loguru import logger
from sqlmodel import Session, select

from src.core.entities.video import PendingValidation, VideoFile
from src.core.ports.api_clients import SearchResult
from src.infrastructure.persistence.models import EpisodeRemapModel
from src.services.season_split import SplitProposal, SplitTarget
from src.services.split_merger import MergeError, merge_parts, merged_filename


def merged_output(target: SplitTarget, season: int) -> Path:
    """Chemin du fichier fusionné d'un épisode, à côté de ses parties."""
    first = target.sources[0].path
    return first.with_name(merged_filename(first, season, target.episode))


def run_merges(
    proposal: SplitProposal,
    season: int,
) -> dict[int, Path]:
    """
    Fusionne chaque épisode livré en plusieurs parties (bloquant).

    Returns:
        {numéro d'épisode officiel: fichier fusionné}

    Raises:
        MergeError: une fusion a échoué ; celles déjà faites sont supprimées.
    """
    for source in (s for t in proposal.targets for s in t.sources):
        try:
            if source.path.stat().st_nlink > 1:
                raise MergeError(f"fichier déjà rangé : {source.path.name}")
        except OSError as exc:
            raise MergeError(f"fichier introuvable : {source.path.name}") from exc

    done: dict[int, Path] = {}
    try:
        for target in proposal.merges:
            output = merged_output(target, season)
            done[target.episode] = merge_parts([s.path for s in target.sources], output)
    except Exception:
        discard_merges(done)
        raise
    return done


def discard_merges(merged: dict[int, Path]) -> None:
    """Supprime des fichiers fusionnés qui ne serviront pas."""
    for path in merged.values():
        path.unlink(missing_ok=True)


def record_remaps(
    session: Session,
    tvdb_id: int,
    season: int,
    proposal: SplitProposal,
    merged: dict[int, Path],
) -> None:
    """Enregistre le numéro retenu de chaque fichier de la saison."""
    paths = [str(s.path) for t in proposal.targets for s in t.sources]
    paths += [str(p) for p in merged.values()]
    for old in session.exec(
        select(EpisodeRemapModel).where(EpisodeRemapModel.source_path.in_(paths))
    ).all():
        session.delete(old)
    session.flush()

    def _add(path: Path, episode: int, target: int, merged_path: Path | None = None):
        session.add(
            EpisodeRemapModel(
                source_path=str(path),
                tvdb_id=tvdb_id,
                source_season=season,
                source_episode=episode,
                target_season=season,
                target_episode=target,
                merged_path=str(merged_path) if merged_path else None,
            )
        )

    for target in proposal.targets:
        output = merged.get(target.episode)
        for source in target.sources:
            _add(source.path, source.episode, target.episode, output)
        if output:
            _add(output, target.episode, target.episode)
    session.commit()


async def validate_season(
    proposal: SplitProposal,
    merged: dict[int, Path],
    candidate: SearchResult,
    validation_service,
    pending_repo,
    video_file_repo,
    media_info_extractor,
) -> tuple[int, list[str]]:
    """
    Remplace les parties par leur fichier fusionné et valide toute la saison.

    Returns:
        (nombre de fichiers validés, noms de ceux restés en attente)
    """
    # Lectures faillibles (NAS, mediainfo) avant toute écriture en base
    video_files = {
        episode: VideoFile(
            path=output,
            filename=output.name,
            size_bytes=output.stat().st_size,
            media_info=await asyncio.to_thread(media_info_extractor.extract, output),
        )
        for episode, output in merged.items()
    }

    # La fusion a pu durer : repartir des entrées telles qu'elles sont en base
    fresh: dict[str, PendingValidation] = {}
    for source in (s for t in proposal.targets for s in t.sources):
        entry = pending_repo.get_by_id(source.pending.id)
        if entry is None:
            raise RuntimeError(f"{source.path.name} n'est plus dans la file")
        fresh[source.pending.id] = entry

    queue: list[PendingValidation] = []
    for target in proposal.targets:
        if target.episode not in video_files:
            queue.append(fresh[target.sources[0].pending.id])
            continue
        video_file = video_file_repo.save(video_files[target.episode])
        queue.append(
            pending_repo.save(PendingValidation(video_file=video_file, candidates=[]))
        )
        for source in target.sources:
            pending_repo.delete(source.pending.id)
            if source.pending.video_file and source.pending.video_file.id:
                video_file_repo.delete(source.pending.video_file.id)

    validated = 0
    failed: list[str] = []
    for pending in queue:
        try:
            await validation_service.validate_candidate(pending, candidate)
            validated += 1
        except Exception as exc:
            logger.warning(
                "Validation échouée pour {} : {}", pending.video_file.filename, exc
            )
            failed.append(pending.video_file.filename)
    return validated, failed
