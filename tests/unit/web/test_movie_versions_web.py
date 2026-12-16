"""Fiche, lecture et vignette d'un film conservé en plusieurs versions."""

from fastapi.testclient import TestClient
from sqlmodel import SQLModel, Session, create_engine

from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import MovieModel, MovieVersionModel
from src.web.app import app


def _setup(tmp_path, *, with_version=True):
    engine = create_engine(f"sqlite:///{tmp_path}/test.db")
    SQLModel.metadata.create_all(engine)
    database._engine = engine
    uhd = tmp_path / "Gladiator (2000) MULTi HEVC 2160p.mkv"
    fhd = tmp_path / "Gladiator (2000) MULTi HEVC 1080p.mkv"
    uhd.write_bytes(b"x")
    fhd.write_bytes(b"x")
    with Session(engine) as s:
        movie = MovieModel(
            title="Gladiator",
            year=2000,
            tmdb_id=98,
            file_path=str(uhd),
            resolution="3840x2160",
            codec_video="HEVC",
            codec_audio="TrueHD",
            file_size_bytes=9_400_000_000,
        )
        s.add(movie)
        s.commit()
        s.refresh(movie)
        version_id = None
        if with_version:
            version = MovieVersionModel(
                movie_id=movie.id,
                file_path=str(fhd),
                symlink_path=str(fhd),
                resolution="1920x1080",
                codec_video="HEVC",
                codec_audio="AC3",
                file_size_bytes=8_100_000_000,
            )
            s.add(version)
            s.commit()
            s.refresh(version)
            version_id = version.id
        return movie.id, version_id


def test_fiche_affiche_le_bloc_versions(tmp_path):
    movie_id, version_id = _setup(tmp_path)
    body = TestClient(app).get(f"/library/movies/{movie_id}").text
    assert "Versions" in body
    assert "par défaut" in body
    assert "TrueHD" in body
    assert "AC3" in body
    assert f"/library/movie-versions/{version_id}/play" in body


def test_fiche_sans_version_n_affiche_pas_le_bloc(tmp_path):
    movie_id, _ = _setup(tmp_path, with_version=False)
    body = TestClient(app).get(f"/library/movies/{movie_id}").text
    assert "lib-detail-versions" not in body


def test_play_version_inconnue_renvoie_404(tmp_path):
    _setup(tmp_path)
    resp = TestClient(app).post("/library/movie-versions/99999/play")
    assert resp.status_code == 404


def test_play_version_lance_le_lecteur_sur_son_fichier(tmp_path, monkeypatch):
    _, version_id = _setup(tmp_path)
    import src.web.routes.library.player as player

    launched = {}

    def fake_launch(path, profile_name=None, symlink_path=None):
        launched["path"] = str(path)
        return 4242, None, "mpv"

    monkeypatch.setattr(player, "_launch_player", fake_launch)
    resp = TestClient(app).post(f"/library/movie-versions/{version_id}/play")
    assert resp.status_code == 200
    assert launched["path"].endswith("1080p.mkv")


def test_stream_version_sert_son_fichier(tmp_path):
    _, version_id = _setup(tmp_path)
    resp = TestClient(app).get(f"/library/movie-versions/{version_id}/stream")
    assert resp.status_code in (200, 206)


def test_vignette_indique_le_nombre_de_versions(tmp_path):
    _setup(tmp_path)
    body = TestClient(app).get("/library/", headers={"HX-Request": "true"}).text
    assert "2 versions" in body


def test_vignette_sans_version_sans_badge(tmp_path):
    _setup(tmp_path, with_version=False)
    body = TestClient(app).get("/library/", headers={"HX-Request": "true"}).text
    assert "versions" not in body.split("lib-grid", 1)[-1].split("lib-card-title")[0]
