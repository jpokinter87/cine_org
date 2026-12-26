"""Un fichier en échec n'empêche pas d'enregistrer les fiches des autres."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from src.adapters.cli.validation.batch_display import execute_batch_transfer
from src.core.entities.media import Movie
from src.infrastructure.persistence.models import MovieModel
from src.web.routes.transfer import TransferProgress, _run_web_transfer

NAMES = ("Alien", "Brazil", "Casino")


@pytest.fixture
def lot(tmp_path):
    """Trois films à ranger ; le transfert déplace vraiment les fichiers."""
    engine = create_engine(
        f"sqlite:///{tmp_path}/t.db", connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(engine)
    transfers = []
    for number, name in enumerate(NAMES, 1):
        source = tmp_path / f"{name}.src.mkv"
        source.write_bytes(name.encode())
        transfers.append(
            {
                "source": source,
                "destination": tmp_path / "storage" / f"{name}.mkv",
                "symlink_destination": None,
                "new_filename": f"{name}.mkv",
                "movie": Movie(tmdb_id=number, title=name, year=1980),
            }
        )

    def transfer_file(source, destination, **_):
        Path(destination).parent.mkdir(exist_ok=True)
        source.rename(destination)
        return SimpleNamespace(success=True, conflict=None, error=None)

    transferer = SimpleNamespace(
        check_conflict=lambda *_: None, transfer_file=transfer_file
    )
    container = MagicMock()
    container.config.return_value = SimpleNamespace(
        storage_dir=tmp_path / "storage", video_dir=tmp_path / "video"
    )
    container.transferer_service.return_value = transferer
    container.session.side_effect = lambda: Session(engine)
    return SimpleNamespace(
        engine=engine, transfers=transfers, transferer=transferer, container=container
    )


def _titles(lot) -> list[str]:
    with Session(lot.engine) as session:
        return sorted(session.exec(select(MovieModel.title)).all())


def _run(lot) -> TransferProgress:
    progress = TransferProgress()
    asyncio.run(_run_web_transfer(lot.container, lot.transfers, progress))
    return progress


def test_erreur_inattendue_au_milieu_du_lot(lot):
    def check_conflict(source, _destination):
        if source.name.startswith("Brazil"):
            raise OSError("NAS injoignable")

    lot.transferer.check_conflict = check_conflict
    progress = _run(lot)

    assert _titles(lot) == ["Alien", "Casino"]
    assert progress.error_files == ["Brazil.mkv (NAS injoignable)"]
    assert (progress.transferred, progress.errors) == (2, 1)
    assert progress.complete and progress.error is None
    assert lot.transfers[1]["source"].exists()


def test_erreur_en_affichant_un_conflit_ne_bloque_pas_l_ecran(lot):
    """La description du doublon échoue une fois le dialogue annoncé."""
    lot.transfers[0]["has_duplicate"] = True
    lot.transfers[0]["duplicate_match"] = SimpleNamespace(
        quality=None, existing_dir=Path("/absent")
    )
    progress = _run(lot)

    assert _titles(lot) == ["Brazil", "Casino"]
    assert not progress.conflict_pending
    assert progress.complete


def test_base_inaccessible_signalee_pour_chaque_fichier(lot):
    lot.container.session.side_effect = RuntimeError("base verrouillée")
    progress = _run(lot)

    assert len(progress.error_files) == 3
    assert all("fiche non créée : base verrouillée" in e for e in progress.error_files)
    assert progress.error is None


def test_cli_continue_apres_une_exception(lot):
    move = lot.transferer.transfer_file

    def transfer_file(source, destination, **kwargs):
        if source.name.startswith("Brazil"):
            raise OSError("NAS injoignable")
        return move(source, destination, **kwargs)

    lot.transferer.transfer_file = transfer_file
    results = asyncio.run(execute_batch_transfer(lot.transfers, lot.transferer))
    assert [r["success"] for r in results] == [True, False, True]
    assert results[1]["error"] == "NAS injoignable"


def test_process_affiche_les_fichiers_non_ranges(lot, monkeypatch):
    """Commande « process » : l'échec d'un fichier ne passe pas inaperçu."""
    from io import StringIO

    from rich.console import Console
    from rich.prompt import Confirm

    from src.services.workflow.transfer_step import TransferStepMixin

    lot.transferer.transfer_file = MagicMock(side_effect=OSError("NAS injoignable"))
    monkeypatch.setattr(Confirm, "ask", lambda *_, **__: True)
    step = TransferStepMixin()
    step._container = lot.container
    step._transferer = lot.transferer
    step._console = Console(file=StringIO(), width=200)
    config = SimpleNamespace(storage_dir=Path("/s"), video_dir=Path("/v"))
    asyncio.run(
        step._execute_transfers(config, SimpleNamespace(transfers=lot.transfers))
    )
    assert "Brazil.src.mkv : NAS injoignable" in step._console.file.getvalue()
