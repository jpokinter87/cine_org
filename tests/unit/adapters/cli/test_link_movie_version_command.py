"""Commande CLI link-movie-version."""

from unittest.mock import MagicMock, patch

from sqlmodel import SQLModel, Session, create_engine, select
from typer.testing import CliRunner

from src.infrastructure.persistence.models import MovieModel, MovieVersionModel
from src.main import app


def _env(tmp_path):
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    session = Session(engine)
    main = tmp_path / "Gladiator (2000) MULTi HEVC 1080p.mkv"
    other = tmp_path / "Gladiator (2000) MULTi HEVC 2160p.mkv"
    main.write_bytes(b"x")
    other.write_bytes(b"x")
    link = tmp_path / "lien 2160p.mkv"
    link.symlink_to(other)
    movie = MovieModel(title="Gladiator", year=2000, file_path=str(main))
    session.add(movie)
    session.commit()
    session.refresh(movie)
    container = MagicMock()
    container.session.return_value = session
    return session, movie.id, link, other, container


def _invoke(container, *args):
    with patch(
        "src.adapters.cli.commands.link_movie_version_command.Container",
        return_value=container,
    ):
        return CliRunner().invoke(app, ["link-movie-version", *args])


def test_simulation_n_ecrit_rien(tmp_path):
    session, movie_id, link, _, container = _env(tmp_path)
    result = _invoke(container, str(movie_id), str(link))
    assert result.exit_code == 0, result.output
    assert "Simulation" in result.output
    assert session.exec(select(MovieVersionModel)).all() == []


def test_apply_rattache_et_garde_la_meilleure_par_defaut(tmp_path):
    session, movie_id, link, other, container = _env(tmp_path)
    with patch(
        "src.services.duplicate_detector.score_video_file",
        side_effect=lambda p: 90.0 if "2160p" in str(p) else 50.0,
    ):
        result = _invoke(container, str(movie_id), str(link), "--apply")
    assert result.exit_code == 0, result.output
    movie = session.get(MovieModel, movie_id)
    assert movie.file_path == str(other)
    (version,) = session.exec(select(MovieVersionModel)).all()
    assert version.file_path.endswith("1080p.mkv")


def test_symlink_casse_refuse(tmp_path):
    _, movie_id, _, _, container = _env(tmp_path)
    result = _invoke(container, str(movie_id), str(tmp_path / "absent.mkv"))
    assert result.exit_code == 1
