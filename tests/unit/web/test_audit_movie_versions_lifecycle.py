"""Audit M10 : les versions d'un film suivent tout son cycle de vie."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from src.adapters.file_system import FileSystemAdapter
from src.core.entities.media import Movie
from src.infrastructure.persistence.models import (
    MovieModel,
    MoviePartModel,
    MovieVersionModel,
    TrashModel,
    VideoFileModel,
)
from src.services import transfer_persistence
from src.services.duplicate_detector import DuplicateDetector
from src.services.transfer_persistence import persist_transferred
from src.services.transferer import ConflictInfo, ConflictType
from src.services.trash_service import restore_trash_item
from src.web.routes.library.delete import _delete_movie_record, _movie_is_phantom
from src.web.routes.library.reassociate import _rename_symlink_if_needed
from src.web.routes.transfer import (
    TransferProgress,
    _free_names,
    _run_web_transfer,
    _sandbox_existing,
)


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture
def library(tmp_path):
    """Fabrique un fichier du storage et son symlink ; renvoie (fichier, lien)."""

    def make(name: str) -> tuple[Path, Path]:
        file, link = tmp_path / "storage" / name, tmp_path / "video" / name
        for path in (file, link):
            path.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(name.encode())
        link.symlink_to(file)
        return file, link

    return make


def _movie_with_version(session, library):
    (main, main_link), (other, other_link) = library("A.mkv"), library("B.mkv")
    movie = MovieModel(
        tmdb_id=1, title="Film", file_path=str(main), symlink_path=str(main_link)
    )
    session.add(movie)
    session.commit()
    version = MovieVersionModel(
        movie_id=movie.id, file_path=str(other), symlink_path=str(other_link)
    )
    session.add_all([version, VideoFileModel(path=str(other), filename="B.mkv")])
    session.commit()
    return movie, version


def test_suppression_retire_tous_les_symlinks_et_restauration_les_rend(
    session, library
):
    movie, version = _movie_with_version(session, library)
    links = [Path(movie.symlink_path), Path(version.symlink_path)]
    _delete_movie_record(session, movie, FileSystemAdapter(), "test")
    session.commit()
    assert not any(link.is_symlink() for link in links)
    assert session.exec(select(VideoFileModel)).all() == []

    restore_trash_item(session, session.exec(select(TrashModel)).one())
    assert all(link.is_symlink() and link.exists() for link in links)


@pytest.mark.parametrize("model", [MovieVersionModel, MoviePartModel])
def test_film_avec_un_fichier_annexe_n_est_pas_fantome(session, model):
    movie = MovieModel(tmdb_id=1, title="Film")
    session.add(movie)
    session.commit()
    assert _movie_is_phantom(session, movie)
    extra = {"part_number": 2} if model is MoviePartModel else {}
    session.add(model(movie_id=movie.id, file_path="/f.mkv", **extra))
    session.commit()
    assert not _movie_is_phantom(session, movie)


def test_reassociation_renomme_le_symlink_d_une_version(library):
    _, link = library("Faux (2000) 1080p.mkv")
    version = MovieVersionModel(movie_id=1, symlink_path=str(link))
    _rename_symlink_if_needed(MovieModel(title="Vrai", year=2001), version)
    assert Path(version.symlink_path).name == "Vrai (2001) 1080p.mkv"
    assert Path(version.symlink_path).is_symlink()


def _persist(session, dest: Path, **movie):
    transfer = {"is_series": False, "movie": Movie(tmdb_id=1, title="Film", **movie)}
    outcome = persist_transferred(session, transfer, dest, None)
    assert outcome.error is None


def test_garder_le_nouveau_ne_laisse_aucun_fichier_sans_fiche(
    session, library, monkeypatch
):
    """La version B est remplacée par C : A, toujours là, devient une version."""
    monkeypatch.setattr(transfer_persistence, "ensure_best_primary", lambda *a: False)
    movie, version = _movie_with_version(session, library)
    movie.file_hash = "ancien"
    session.commit()
    main = movie.file_path
    Path(version.file_path).unlink()
    new, _ = library("C.mkv")
    _persist(session, new)

    session.refresh(movie)
    assert (movie.file_path, movie.file_hash) == (str(new), None)
    rows = session.exec(select(MovieVersionModel)).all()
    assert [v.file_path for v in rows] == [main]


def test_garder_le_nouveau_remet_la_meilleure_version_par_defaut(
    session, library, monkeypatch
):
    called = []
    monkeypatch.setattr(
        transfer_persistence, "ensure_best_primary", lambda s, i: called.append(i)
    )
    movie, _ = _movie_with_version(session, library)
    _persist(session, library("C.mkv")[0])
    assert called == [movie.id]


def test_partie_2_ne_touche_pas_aux_donnees_techniques_de_la_partie_1(session, library):
    _persist(session, library("P1.mkv")[0], resolution="4K", file_size_bytes=100)
    transfer = {
        "is_series": False,
        "movie": Movie(tmdb_id=1, title="Film", resolution="SD", file_size_bytes=5),
        "movie_part_number": 2,
    }
    persist_transferred(session, transfer, library("P2.mkv")[0], None)
    movie = session.exec(select(MovieModel)).one()
    assert (movie.resolution, movie.file_size_bytes) == ("4K", 100)


def test_echec_en_cours_d_enregistrement_ne_laisse_rien(session, monkeypatch):
    monkeypatch.setattr(
        transfer_persistence, "_drop_replaced_versions", MagicMock(side_effect=OSError)
    )
    transfer = {"is_series": False, "movie": Movie(tmdb_id=1, title="Film")}
    assert persist_transferred(session, transfer, Path("/x.mkv"), None).error
    assert session.exec(select(MovieModel)).all() == []


def test_suffixe_libre(tmp_path):
    for name in ("F.mkv", "F (2).mkv"):
        (tmp_path / name).touch()
    assert _free_names(tmp_path / "F.mkv", None)[0].name == "F (3).mkv"


def _run(tmp_path, transfer, conflict, choice=None):
    transferer = MagicMock()
    transferer.check_conflict.return_value = ConflictInfo(
        conflict, transfer["destination"], "a", "b"
    )
    transferer.transfer_file.return_value = SimpleNamespace(success=True, error=None)
    container = MagicMock()
    container.config.return_value = SimpleNamespace(
        storage_dir=tmp_path, video_dir=tmp_path
    )
    container.transferer_service.return_value = transferer
    progress = TransferProgress()

    async def scenario():
        task = asyncio.create_task(_run_web_transfer(container, [transfer], progress))
        while not task.done():
            if progress.conflict_pending:
                assert choice, "aucune question attendue"
                progress.conflict_choice = choice
                progress.conflict_event.set()
            await asyncio.sleep(0.01)

    asyncio.run(asyncio.wait_for(scenario(), 10))
    return container, transferer, progress


def _collision(tmp_path) -> dict:
    source, dest = tmp_path / "s.mkv", tmp_path / "Film.mkv"
    source.write_bytes(b"new")
    dest.write_bytes(b"old")
    return {
        "source": source,
        "destination": dest,
        "new_filename": dest.name,
        "pending": SimpleNamespace(id="7", video_file=None),
    }


def test_garder_les_deux_ne_redemande_rien(tmp_path):
    transfer = _collision(tmp_path) | {
        "has_duplicate": True,
        "duplicate_match": SimpleNamespace(existing_dir=tmp_path / "Film.mkv"),
        "duplicate_resolution": "keep_both",
    }
    _, transferer, progress = _run(tmp_path, transfer, ConflictType.NAME_COLLISION)
    assert transferer.transfer_file.call_args.args[1].name == "Film (2).mkv"
    assert transfer["movie_version"] is True
    assert progress.transferred == 1


def test_garder_l_ancien_sur_collision_sort_de_la_file(tmp_path):
    container, _, _ = _run(
        tmp_path, _collision(tmp_path), ConflictType.NAME_COLLISION, "keep_old"
    )
    container.pending_validation_repository().delete.assert_called_once_with("7")


def test_bac_a_sable_n_ecrase_rien_et_vise_le_bon_episode(tmp_path):
    storage, video = tmp_path / "storage", tmp_path / "video"
    season = Path("S") / "Saison 01"
    for root in (storage, video):
        (root / season).mkdir(parents=True)
    for name in ("S01E10.mkv", "S01E100.mkv"):
        (storage / season / name).write_bytes(b"live")
        (video / season / name).symlink_to(storage / season / name)
    old = tmp_path / "sandbox" / season / "S01E10.mkv"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"older")

    assert _sandbox_existing(
        video / "S", tmp_path / "sandbox", storage, video, episode_key="S01E10"
    )
    assert old.read_bytes() == b"older"
    assert old.with_name("S01E10 (2).mkv").read_bytes() == b"live"
    assert (storage / season / "S01E100.mkv").exists()
    assert (video / season / "S01E100.mkv").is_symlink()


def test_film_a_plat_compare_a_la_meilleure_version(tmp_path, monkeypatch):
    monkeypatch.setattr(
        DuplicateDetector,
        "_extract_mediainfo",
        staticmethod(lambda path: DuplicateDetector._MediaInfoResult()),
    )
    films = tmp_path / "Films"
    films.mkdir()
    for name in ("480p XviD", "2160p HEVC", "720p x264"):
        (films / f"Film (2000) {name}.mkv").write_bytes(b"x")
    match = DuplicateDetector().detect_all("Film", 2000, tmp_path)[0]
    assert "2160p" in match.existing_dir.name


def test_reconciliation_met_a_jour_les_versions(session, library, monkeypatch):
    from src.infrastructure.persistence import database
    from src.web.routes import maintenance

    _, version = _movie_with_version(session, library)
    version_id = version.id
    monkeypatch.setattr(database, "get_engine", lambda: session.get_bind())
    monkeypatch.setattr(maintenance, "_ensure_symlink_path_columns", lambda: None)
    monkeypatch.setitem(
        maintenance._analysis_cache,
        "check_symlink_index",
        {version.file_path: Path("/video/nouveau.mkv")},
    )
    maintenance._run_reconcile_db(dry_run=False)
    session.expire_all()
    updated = session.get(MovieVersionModel, version_id)
    assert updated.symlink_path == "/video/nouveau.mkv"
