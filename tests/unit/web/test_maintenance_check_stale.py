"""Audit M1 : le diagnostic d'intégrité ne supprime aucun symlink."""

import asyncio
from types import SimpleNamespace

import pytest
from sqlmodel import Session, SQLModel, create_engine
from sqlmodel.pool import StaticPool

from src.infrastructure.persistence.models import MovieModel, MovieVersionModel
from src.web.routes import maintenance


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Film en deux versions, 1080p cassée, plus un lien résiduel inconnu."""
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(
        "src.infrastructure.persistence.database.get_engine", lambda: engine
    )
    storage, films = tmp_path / "storage", tmp_path / "video" / "Films"
    storage.mkdir()
    films.mkdir(parents=True)
    target = storage / "ok.mkv"
    target.write_bytes(b"x")
    links = SimpleNamespace(
        valid=films / "Dune (2021) FR 2160p.mkv",
        version=films / "Dune (2021) FR 1080p.mkv",
        residue=films / "Dune (2021) VO.mkv",
    )
    links.valid.symlink_to(target)
    links.version.symlink_to(storage / "absent.mkv")
    links.residue.symlink_to(storage / "absent2.mkv")
    with Session(engine) as session:
        movie = MovieModel(title="Dune", year=2021, symlink_path=str(links.valid))
        session.add(movie)
        session.flush()
        session.add(
            MovieVersionModel(
                movie_id=movie.id,
                file_path=str(storage / "absent.mkv"),
                symlink_path=str(links.version),
            )
        )
        session.commit()

    fs = SimpleNamespace(
        find_broken_links=lambda d: [
            p for p in d.rglob("*") if p.is_symlink() and not p.exists()
        ]
    )
    checker = SimpleNamespace(_video_dir=tmp_path / "video", _file_system=fs)
    monkeypatch.setattr(maintenance, "_check_ghost_entries", lambda _: [])
    repair = SimpleNamespace(
        build_file_index=lambda: None, find_possible_targets=lambda _: []
    )
    container = SimpleNamespace(
        config=lambda: SimpleNamespace(
            storage_dir=storage, video_dir=tmp_path / "video"
        ),
        integrity_checker=lambda **_: checker,
        repair_service=lambda **_: repair,
    )
    maintenance._analysis_cache.clear()
    yield SimpleNamespace(links=links, container=container)
    maintenance._analysis_cache.clear()


def _check(env) -> str:
    request = SimpleNamespace(
        client=SimpleNamespace(host="10.0.0.9"),
        scope={},
        app=SimpleNamespace(state=SimpleNamespace(container=env.container)),
    )

    async def _read():
        response = await maintenance.run_check_sse(request)
        return "".join([c async for c in response.body_iterator])

    return asyncio.run(_read())


def test_le_diagnostic_ne_supprime_rien(env):
    page = _check(env)
    assert env.links.version.is_symlink()
    assert env.links.residue.is_symlink()
    assert "1 symlink(s) résiduel(s)" in page or "r\\u00e9siduel" in page


def test_la_reparation_supprime_le_residu_mais_pas_la_version(env):
    _check(env)
    *_, removed = maintenance._run_check_fix_symlinks(
        env.container, env.container.config()
    )
    assert removed == 1
    assert not env.links.residue.is_symlink()
    assert env.links.version.is_symlink()
