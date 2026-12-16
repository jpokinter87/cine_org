"""Enregistrement des fiches après le déplacement réussi d'un fichier."""

from pathlib import Path

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from src.core.entities.media import Episode, Movie, Series
from src.infrastructure.persistence.models import (
    EpisodeModel,
    MovieModel,
    MoviePartModel,
    SeriesModel,
)
from src.services.transfer_persistence import persist_transferred

DEST = Path("/storage/Films/Titre (2020).mkv")
LINK = Path("/video/Films/Titre (2020).mkv")


@pytest.fixture
def engine():
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    return engine


def _movie_transfer(**extra) -> dict:
    return {
        "is_series": False,
        "movie": Movie(tmdb_id=603, title="Titre", year=2020),
        **extra,
    }


def _episode_transfer(season=1, episode=1) -> dict:
    return {
        "is_series": True,
        "series": Series(tvdb_id=81189, title="Série", year=2008),
        "episode": Episode(
            season_number=season, episode_number=episode, title="Pilote"
        ),
    }


def test_film_cree_avec_chemins(engine):
    with Session(engine) as session:
        outcome = persist_transferred(session, _movie_transfer(), DEST, LINK)

    assert outcome.error is None
    assert outcome.series_id is None
    with Session(engine) as s:
        (movie,) = s.exec(select(MovieModel)).all()
        assert movie.tmdb_id == 603
        assert movie.file_path == str(DEST)
        assert movie.symlink_path == str(LINK)


def test_film_existant_mis_a_jour_sans_doublon(engine):
    with Session(engine) as s:
        s.add(MovieModel(tmdb_id=603, title="Ancien", year=2020, file_path="/old"))
        s.commit()

    with Session(engine) as session:
        persist_transferred(session, _movie_transfer(), DEST, LINK)

    with Session(engine) as s:
        (movie,) = s.exec(select(MovieModel)).all()
        assert movie.file_path == str(DEST)
        assert movie.symlink_path == str(LINK)


def test_partie_non_primaire_cree_movie_part_sans_toucher_la_fiche(engine):
    with Session(engine) as session:
        persist_transferred(session, _movie_transfer(), DEST, LINK)
        dest2 = DEST.with_name("Titre (2020) Partie 2.mkv")
        link2 = LINK.with_name("Titre (2020) Partie 2.mkv")
        outcome = persist_transferred(
            session, _movie_transfer(movie_part_number=2), dest2, link2
        )

    assert outcome.error is None
    with Session(engine) as s:
        (movie,) = s.exec(select(MovieModel)).all()
        assert movie.file_path == str(DEST)
        (part,) = s.exec(select(MoviePartModel)).all()
        assert part.movie_id == movie.id
        assert part.part_number == 2
        assert part.file_path == str(dest2)
        assert part.symlink_path == str(link2)


def test_episode_cree_serie_et_episode(engine):
    with Session(engine) as session:
        outcome = persist_transferred(session, _episode_transfer(), DEST, LINK)

    assert outcome.error is None
    with Session(engine) as s:
        (series,) = s.exec(select(SeriesModel)).all()
        (episode,) = s.exec(select(EpisodeModel)).all()
        assert outcome.series_id == series.id
        assert episode.series_id == series.id
        assert (episode.season_number, episode.episode_number) == (1, 1)
        assert episode.file_path == str(DEST)
        assert episode.symlink_path == str(LINK)


def test_episode_existant_reutilise(engine):
    with Session(engine) as s:
        series = SeriesModel(tvdb_id=81189, title="Série", year=2008)
        s.add(series)
        s.commit()
        s.refresh(series)
        s.add(
            EpisodeModel(
                series_id=series.id, season_number=1, episode_number=1, title="X"
            )
        )
        s.commit()

    with Session(engine) as session:
        persist_transferred(session, _episode_transfer(), DEST, LINK)
        persist_transferred(session, _episode_transfer(episode=2), DEST, LINK)

    with Session(engine) as s:
        assert len(s.exec(select(SeriesModel)).all()) == 1
        episodes = s.exec(select(EpisodeModel)).all()
        assert sorted(e.episode_number for e in episodes) == [1, 2]
        assert all(e.file_path == str(DEST) for e in episodes)


def test_erreur_renvoyee_sans_etre_levee(engine):
    transfer = {"is_series": False, "movie": None}

    with Session(engine) as session:
        outcome = persist_transferred(session, transfer, DEST, LINK)
        # La session reste utilisable pour l'élément suivant du lot.
        suivant = persist_transferred(session, _movie_transfer(), DEST, LINK)

    assert outcome.error
    assert outcome.series_id is None
    assert suivant.error is None


def test_lot_renvoie_series_et_echecs(engine):
    from src.services.transfer_persistence import persist_transfers

    lot = [
        {**_episode_transfer(), "destination": DEST, "symlink_destination": LINK},
        {
            "is_series": False,
            "movie": None,
            "new_filename": "Casse.mkv",
            "destination": DEST,
        },
    ]
    with Session(engine) as session:
        series_ids, failures = persist_transfers(session, lot)

    with Session(engine) as s:
        (series,) = s.exec(select(SeriesModel)).all()
    assert series_ids == {series.id}
    assert [name for name, _ in failures] == ["Casse.mkv"]


def test_version_supplementaire_cree_movie_version_sans_toucher_la_fiche(engine):
    from src.infrastructure.persistence.models import MovieVersionModel

    with Session(engine) as s:
        s.add(
            MovieModel(
                tmdb_id=603,
                title="Titre",
                year=2020,
                file_path="/storage/Films/Titre (2020) 1080p.mkv",
                symlink_path="/video/Films/Titre (2020) 1080p.mkv",
                resolution="1920x1080",
            )
        )
        s.commit()

    movie = Movie(
        tmdb_id=603,
        title="Titre",
        year=2020,
        resolution="3840x2160",
        codec_video="HEVC",
        codec_audio="TrueHD",
        languages=("fr", "en"),
        file_size_bytes=42,
    )
    with Session(engine) as session:
        outcome = persist_transferred(
            session,
            {"is_series": False, "movie": movie, "movie_version": True},
            DEST,
            LINK,
        )

    assert outcome.error is None
    with Session(engine) as s:
        (fiche,) = s.exec(select(MovieModel)).all()
        assert fiche.file_path == "/storage/Films/Titre (2020) 1080p.mkv"
        assert fiche.resolution == "1920x1080"
        (version,) = s.exec(select(MovieVersionModel)).all()
        assert version.movie_id == fiche.id
        assert version.file_path == str(DEST)
        assert version.symlink_path == str(LINK)
        assert version.resolution == "3840x2160"
        assert version.codec_audio == "TrueHD"
        assert version.languages_json == '["fr", "en"]'
        assert version.file_size_bytes == 42


def test_version_sans_fiche_existante_cree_une_fiche_normale(engine):
    with Session(engine) as session:
        persist_transferred(session, _movie_transfer(movie_version=True), DEST, LINK)
    with Session(engine) as s:
        (movie,) = s.exec(select(MovieModel)).all()
        assert movie.file_path == str(DEST)
