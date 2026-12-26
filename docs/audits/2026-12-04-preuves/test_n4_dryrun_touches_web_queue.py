"""N4 — `process --dry-run` pendant qu'une file de validation web existe.

Lot 2 : _cleanup_orphans est sauté en dry-run « pour ne pas détruire les
validations en attente de l'interface Web ». Mais le matching réutilise le
VideoFile existant (save() par path) et ajoute son id à created_video_file_ids ;
_cleanup_dry_run supprime alors la 1re PendingValidation de ce VideoFile — celle
de la file web — puis tente de supprimer le VideoFile encore référencé
(FK actives depuis le lot 2).
On rejoue ici exactement la séquence matching_step → _cleanup_dry_run.
"""
import asyncio
from pathlib import Path
from unittest.mock import MagicMock

from sqlmodel import Session, SQLModel, create_engine, select

from src.core.entities.video import PendingValidation, VideoFile
from src.infrastructure.persistence.models import PendingValidationModel
from src.infrastructure.persistence.repositories.pending_validation_repository import (
    SQLModelPendingValidationRepository as PRepo,
)
from src.infrastructure.persistence.repositories.video_file_repository import (
    SQLModelVideoFileRepository as VRepo,
)
from src.services.workflow.dataclasses import WorkflowState
from src.services.workflow.transfer_step import TransferStepMixin


def test_dry_run_keeps_web_queue(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    SQLModel.metadata.create_all(engine)
    session = Session(engine)
    vrepo, prepo = VRepo(session), PRepo(session)
    path = Path("/downloads/Film.2020.mkv")

    # File web existante (validation manuelle en cours)
    vf = vrepo.save(VideoFile(path=path, filename=path.name))
    web = prepo.save(PendingValidation(video_file=vf, candidates=[{"id": "1"}]))

    # Dry-run : matching_step (même séquence que matching_step.py:80-85)
    state = WorkflowState()
    saved_vf = vrepo.save(VideoFile(path=path, filename=path.name))
    state.created_video_file_ids.append(saved_vf.id)
    prepo.save(PendingValidation(video_file=saved_vf, candidates=[]))

    helper = TransferStepMixin()
    container = MagicMock()
    container.pending_validation_repository.return_value = prepo
    container.video_file_repository.return_value = vrepo
    helper._container = container
    helper._console = MagicMock()
    err = None
    try:
        asyncio.run(helper._cleanup_dry_run(state))
    except Exception as e:  # noqa: BLE001
        err = e
        session.rollback()
    print("réutilisation du VideoFile :", saved_vf.id == vf.id)
    print("exception cleanup :", type(err).__name__ if err else None)
    ids = [p.id for p in session.exec(select(PendingValidationModel)).all()]
    print("pending restants :", ids, "— pending web id :", web.id)
    assert int(web.id) in ids, "la validation web a été supprimée par le dry-run"
    assert err is None
