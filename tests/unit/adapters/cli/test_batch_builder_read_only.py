"""La préparation d'un lot de transferts n'écrit rien en base.

Les fiches film / série / épisode ne doivent exister qu'une fois le fichier
réellement rangé (cf. src/services/transfer_persistence.py).
"""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

import src.adapters.cli.batch_builder as bb
from src.core.entities.media import Movie, Series
from src.core.entities.video import PendingValidation, VideoFile
from src.infrastructure.persistence.models import (
    EpisodeModel,
    MovieModel,
    SeriesModel,
)
from src.infrastructure.persistence.repositories.episode_repository import (
    SQLModelEpisodeRepository,
)
from src.infrastructure.persistence.repositories.movie_repository import (
    SQLModelMovieRepository,
)
from src.infrastructure.persistence.repositories.series_repository import (
    SQLModelSeriesRepository,
)
from src.services.renamer import RenamerService


def _pending(pid: str, filename: str, candidate_id: str, source: str):
    return PendingValidation(
        id=pid,
        video_file=VideoFile(id=pid, path=Path(f"/dl/{filename}"), filename=filename),
        candidates=[
            {"id": candidate_id, "title": "Titre", "year": 2020, "source": source}
        ],
        selected_candidate_id=candidate_id,
    )


@pytest.fixture
def engine():
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    return engine


@pytest.fixture
def container(engine):
    session = Session(engine)
    organizer = MagicMock()
    organizer.get_movie_destination.return_value = Path("/storage/Films")
    organizer.get_movie_video_destination.return_value = Path("/video/Films")
    organizer.get_series_destination.return_value = Path("/storage/Séries")
    organizer.get_series_video_destination.return_value = Path("/video/Séries")
    c = MagicMock()
    c.renamer_service.return_value = RenamerService()
    c.organizer_service.return_value = organizer
    c.movie_repository.return_value = SQLModelMovieRepository(session)
    c.series_repository.return_value = SQLModelSeriesRepository(session)
    c.episode_repository.return_value = SQLModelEpisodeRepository(session)
    return c


@pytest.fixture(autouse=True)
def _no_api(monkeypatch):
    async def resolve(source, cid, filename, client):
        return (source == "tvdb", source, cid)

    monkeypatch.setattr(bb, "resolve_media_type", resolve)
    monkeypatch.setattr(bb, "detect_season_remap", AsyncMock(return_value=None))
    monkeypatch.setattr(
        bb,
        "_fetch_tvdb_episode_info",
        AsyncMock(return_value=("Pilote", None, None, None)),
    )
    monkeypatch.setattr(
        bb,
        "_enrich_series_metadata",
        AsyncMock(return_value=(None, None, None, None, None, None)),
    )
    monkeypatch.setattr(
        bb,
        "_enrich_movie_metadata",
        AsyncMock(return_value=((), None, None, None, None)),
    )


@pytest.mark.asyncio
async def test_preparation_ne_cree_aucune_fiche(engine, container):
    pendings = [
        _pending("f1", "Titre.2020.1080p.mkv", "603", "tmdb"),
        _pending("s1", "Serie.S01E01.1080p.mkv", "81189", "tvdb"),
    ]

    transfers = await bb.build_transfers_batch(
        pendings, container, Path("/storage"), Path("/video")
    )

    assert len(transfers) == 2
    with Session(engine) as s:
        assert s.exec(select(MovieModel)).all() == []
        assert s.exec(select(SeriesModel)).all() == []
        assert s.exec(select(EpisodeModel)).all() == []

    film = next(t for t in transfers if not t["is_series"])
    serie = next(t for t in transfers if t["is_series"])
    assert isinstance(film["movie"], Movie) and film["movie"].tmdb_id == 603
    assert isinstance(serie["series"], Series) and serie["series"].tvdb_id == 81189
    assert serie["episode"].season_number == 1
    assert serie["episode"].episode_number == 1
