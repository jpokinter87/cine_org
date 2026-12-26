"""Service des versions multiples d'un film (rattacher, promouvoir, retirer)."""

from pathlib import Path

import pytest
from sqlmodel import SQLModel, Session, create_engine, select

from src.infrastructure.persistence.models import MovieModel, MovieVersionModel
from src.services.movie_versions import (
    FileTech,
    attach_version,
    ensure_best_primary,
    promote_version,
    retire_file,
)

TECH_4K = FileTech(
    resolution="3840x2160",
    codec_video="HEVC",
    codec_audio="TrueHD",
    languages_json='["fr", "en"]',
    file_size_bytes=10,
)


def _no_tech(_path: Path) -> FileTech:
    return TECH_4K


@pytest.fixture
def env(tmp_path):
    storage = tmp_path / "storage"
    video = tmp_path / "video"
    (storage / "Films").mkdir(parents=True)
    (video / "Films").mkdir(parents=True)
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    session = Session(engine)

    def make(name: str) -> tuple[Path, Path]:
        f = storage / "Films" / name
        f.write_bytes(b"x")
        link = video / "Films" / name
        link.symlink_to(f)
        return f, link

    f1, l1 = make("Gladiator (2000) MULTi HEVC 1080p.mkv")
    movie = MovieModel(
        title="Gladiator",
        year=2000,
        tmdb_id=98,
        file_path=str(f1),
        symlink_path=str(l1),
        resolution="1920x1080",
        codec_video="HEVC",
        codec_audio="AC3",
        languages_json='["fr"]',
        file_size_bytes=5,
        file_hash="abc",
    )
    session.add(movie)
    session.commit()
    session.refresh(movie)
    return session, movie, make, storage


def test_attach_version_cree_une_ligne_avec_les_infos_techniques(env):
    session, movie, make, _ = env
    f2, l2 = make("Gladiator (2000) MULTi HEVC 2160p.mkv")

    version = attach_version(session, movie.id, f2, l2, tech_reader=_no_tech)

    rows = session.exec(select(MovieVersionModel)).all()
    assert len(rows) == 1
    assert rows[0].id == version.id
    assert rows[0].movie_id == movie.id
    assert rows[0].file_path == str(f2)
    assert rows[0].symlink_path == str(l2)
    assert rows[0].resolution == "3840x2160"
    assert rows[0].codec_audio == "TrueHD"


def test_attach_version_est_idempotent(env):
    session, movie, make, _ = env
    f2, l2 = make("Gladiator (2000) MULTi HEVC 2160p.mkv")

    attach_version(session, movie.id, f2, l2, tech_reader=_no_tech)
    attach_version(session, movie.id, f2, l2, tech_reader=_no_tech)

    assert len(session.exec(select(MovieVersionModel)).all()) == 1


def test_attach_version_refuse_le_fichier_principal(env):
    session, movie, _, _ = env
    with pytest.raises(ValueError):
        attach_version(
            session,
            movie.id,
            Path(movie.file_path),
            Path(movie.symlink_path),
            tech_reader=_no_tech,
        )


def test_promote_version_permute_fiche_et_version(env):
    session, movie, make, _ = env
    f1, l1 = movie.file_path, movie.symlink_path
    f2, l2 = make("Gladiator (2000) MULTi HEVC 2160p.mkv")
    version = attach_version(session, movie.id, f2, l2, tech_reader=_no_tech)

    promote_version(session, version.id)

    session.refresh(movie)
    session.refresh(version)
    assert movie.file_path == str(f2)
    assert movie.symlink_path == str(l2)
    assert movie.resolution == "3840x2160"
    assert movie.codec_audio == "TrueHD"
    assert movie.file_hash is None
    assert version.file_path == f1
    assert version.symlink_path == l1
    assert version.resolution == "1920x1080"
    assert version.codec_audio == "AC3"
    assert version.languages_json == '["fr"]'


def test_ensure_best_primary_promeut_la_meilleure_version(env):
    session, movie, make, _ = env
    f2, l2 = make("Gladiator (2000) MULTi HEVC 2160p.mkv")
    attach_version(session, movie.id, f2, l2, tech_reader=_no_tech)

    scores = {movie.file_path: 50.0, str(f2): 80.0}
    changed = ensure_best_primary(session, movie.id, scorer=lambda p: scores[str(p)])

    session.refresh(movie)
    assert changed is True
    assert movie.file_path == str(f2)


def test_ensure_best_primary_ne_change_rien_si_la_principale_est_la_meilleure(env):
    session, movie, make, _ = env
    f1 = movie.file_path
    f2, l2 = make("Gladiator (2000) MULTi HEVC 2160p.mkv")
    attach_version(session, movie.id, f2, l2, tech_reader=_no_tech)

    scores = {f1: 80.0, str(f2): 80.0}
    changed = ensure_best_primary(session, movie.id, scorer=lambda p: scores[str(p)])

    session.refresh(movie)
    assert changed is False
    assert movie.file_path == f1


def test_retire_file_deplace_en_corbeille_et_retire_le_symlink(env):
    session, movie, make, storage = env
    f2, l2 = make("Gladiator (2000) MULTi HEVC 2160p.mkv")

    trashed = retire_file(f2, l2, storage_dir=storage)

    assert trashed == storage / ".trash" / "Films" / f2.name
    assert trashed.exists()
    assert not f2.exists()
    assert not l2.is_symlink()


def test_retire_file_refuse_un_fichier_hors_storage(env, tmp_path):
    _, _, _, storage = env
    outside = tmp_path / "ailleurs.mkv"
    outside.write_bytes(b"x")
    with pytest.raises(ValueError):
        retire_file(outside, None, storage_dir=storage)
    assert outside.exists()


def test_retire_file_ne_ecrase_pas_un_fichier_deja_en_corbeille(env):
    _, _, make, storage = env
    f2, l2 = make("Gladiator (2000) MULTi HEVC 2160p.mkv")
    (storage / ".trash" / "Films").mkdir(parents=True)
    (storage / ".trash" / "Films" / f2.name).write_bytes(b"ancien")

    with pytest.raises(FileExistsError):
        retire_file(f2, l2, storage_dir=storage)
    assert f2.exists()
    assert l2.is_symlink()


def test_count_versions_by_movie_compte_la_version_par_defaut(env):
    from src.services.movie_versions import count_versions_by_movie

    session, movie, make, _ = env
    assert count_versions_by_movie(session) == {}
    f2, l2 = make("Gladiator (2000) MULTi HEVC 2160p.mkv")
    attach_version(session, movie.id, f2, l2, tech_reader=_no_tech)
    assert count_versions_by_movie(session) == {movie.id: 2}
