"""Tests : scan incrémental de l'écran Import (la file n'est plus vidée)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from src.core.entities.video import PendingValidation, ValidationStatus, VideoFile
from src.infrastructure.persistence.models import (
    PendingValidationModel,
    VideoFileModel,
)
from src.infrastructure.persistence.repositories.pending_validation_repository import (
    SQLModelPendingValidationRepository,
)
from src.infrastructure.persistence.repositories.video_file_repository import (
    SQLModelVideoFileRepository,
)
from src.services.validation import ValidationService
from src.web.routes import workflow as workflow_mod
from src.web.routes.workflow import WorkflowProgress, _run_web_workflow


def _result(name: str):
    path = Path(f"/dl/Films/{name}")
    return SimpleNamespace(video_file=VideoFile(path=path, filename=name))


@pytest.fixture
def env(monkeypatch):
    """Base réelle en mémoire, scanner et matching simulés."""
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(engine)
    session = Session(engine)
    prepo = SQLModelPendingValidationRepository(session)
    vrepo = SQLModelVideoFileRepository(session)
    service = ValidationService(prepo, MagicMock())
    service.collect_ambiguous_ids = MagicMock(return_value=set())
    service.collect_season_remap_ids = AsyncMock(return_value={})
    auto = []

    async def _auto(pend):
        auto.append(pend.video_file.filename)
        return SimpleNamespace(auto_validated=False)

    service.process_auto_validation = _auto

    matched = []

    async def _create(result, *args, **kwargs):
        matched.append(result.video_file.filename)
        vf = VideoFile(path=result.video_file.path, filename=result.video_file.filename)
        return vf, PendingValidation(video_file=vf, candidates=[{"id": "c-new"}])

    monkeypatch.setattr(workflow_mod, "create_pending_validation", _create)
    detector = MagicMock()
    detector.return_value.find_excess_episode_groups = AsyncMock(return_value=[])
    monkeypatch.setattr(workflow_mod, "AnomalyDetector", detector)

    scanner = MagicMock()
    scanner.scan_undersized_files.return_value = iter([])
    scanner.incomplete_files = []
    container = MagicMock()
    container.scanner_service.return_value = scanner
    container.validation_service.return_value = service
    container.pending_validation_repository.return_value = prepo
    container.video_file_repository.return_value = vrepo

    def _seed(name, status, selected=None):
        path = Path(f"/dl/Films/{name}")
        vf = vrepo.save(VideoFile(path=path, filename=name))
        return prepo.save(
            PendingValidation(
                video_file=vf,
                candidates=[{"id": "c-old"}],
                validation_status=status,
                selected_candidate_id=selected,
            )
        )

    def _scan(*names):
        scanner.scan_downloads.return_value = iter([_result(n) for n in names])

    def _queue():
        rows = session.exec(select(PendingValidationModel)).all()
        out = {}
        for row in rows:
            vf = session.get(VideoFileModel, row.video_file_id)
            out[vf.filename] = (row.validation_status, row.selected_candidate_id)
        return out

    yield SimpleNamespace(
        container=container,
        seed=_seed,
        scan=_scan,
        queue=_queue,
        matched=matched,
        auto=auto,
        session=session,
    )
    session.close()


async def _run(env, filter_type="all"):
    progress = WorkflowProgress()
    await _run_web_workflow(env.container, filter_type, progress)
    assert progress.error is None
    return progress


@pytest.mark.asyncio
async def test_choix_retrouve_est_conserve_sans_nouveau_matching(env):
    env.seed("Heat.1995.mkv", ValidationStatus.VALIDATED, selected="c-old")
    env.seed("Dune.2021.mkv", ValidationStatus.PENDING)
    env.scan("Heat.1995.mkv", "Dune.2021.mkv", "Anora.2024.mkv")

    progress = await _run(env)

    queue = env.queue()
    assert queue["Heat.1995.mkv"] == ("validated", "c-old")
    assert queue["Dune.2021.mkv"][0] == "pending"
    assert queue["Anora.2024.mkv"][0] == "pending"
    assert env.matched == ["Anora.2024.mkv"]
    assert env.auto == ["Anora.2024.mkv"]
    assert progress.scanned == 1
    assert progress.kept == 2
    assert progress.removed == 0


@pytest.mark.asyncio
async def test_fichier_disparu_est_retire(env):
    env.seed("Heat.1995.mkv", ValidationStatus.VALIDATED, selected="c-old")
    env.seed("Parti.2020.mkv", ValidationStatus.PENDING)
    env.scan("Heat.1995.mkv")

    progress = await _run(env)

    assert set(env.queue()) == {"Heat.1995.mkv"}
    assert progress.removed == 1
    assert len(env.session.exec(select(VideoFileModel)).all()) == 1


@pytest.mark.asyncio
async def test_fichier_ignore_est_reanalyse(env):
    env.seed("Ignore.2020.mkv", ValidationStatus.REJECTED)
    env.scan("Ignore.2020.mkv")

    await _run(env)

    assert env.queue() == {"Ignore.2020.mkv": ("pending", None)}
    assert env.matched == ["Ignore.2020.mkv"]


@pytest.mark.asyncio
async def test_scan_filtre_ne_retire_rien(env):
    env.seed("Serie.S01E01.mkv", ValidationStatus.VALIDATED, selected="c-old")
    env.scan("Heat.1995.mkv")

    progress = await _run(env, filter_type="movies")

    assert set(env.queue()) == {"Serie.S01E01.mkv", "Heat.1995.mkv"}
    assert progress.removed == 0
