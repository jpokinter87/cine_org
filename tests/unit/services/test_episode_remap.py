"""Tests : numéros retenus, parties réunies et suivi du seeding."""

from __future__ import annotations

import os
from unittest.mock import MagicMock

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from src.core.entities.video import VideoFile
from src.infrastructure.persistence.models import (
    EpisodeModel,
    EpisodeRemapModel,
    HardlinkModel,
    SeriesModel,
)
from src.services.episode_remap import (
    drop_stale_remaps,
    merged_part_paths,
    purgeable_part_paths,
    resolve_series_info,
    settle_merged_file,
)


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture
def season(session, tmp_path):
    """E01 + E02 réunis, E03 renuméroté en E02."""
    dl = tmp_path / "dl"
    dl.mkdir()
    paths = {n: dl / f"X.S01E0{n}.mkv" for n in (1, 2, 3)}
    merged = dl / "X.S01E01.FUSION.mkv"
    for p in [*paths.values(), merged]:
        p.write_bytes(b"v")
    for n, target in ((1, 1), (2, 1), (3, 2)):
        session.add(
            EpisodeRemapModel(
                source_path=str(paths[n]),
                tvdb_id=9,
                source_season=1,
                source_episode=n,
                target_season=1,
                target_episode=target,
                merged_path=str(merged) if n < 3 else None,
            )
        )
    session.commit()
    return paths, merged


def _store(session, tmp_path, merged):
    stored = tmp_path / "storage.mkv"
    os.rename(merged, stored)
    os.link(stored, merged)  # lien de seeding posé par le transfert
    session.add(
        HardlinkModel(
            download_path=str(merged),
            storage_path=str(stored),
            expires_at=__import__("src.utils.helpers", fromlist=["utcnow"]).utcnow(),
        )
    )
    session.commit()
    settle_merged_file(session, merged, stored)
    return stored


def test_numero_retenu_puis_nom_de_fichier(session, season):
    paths, _ = season
    known = VideoFile(path=paths[3], filename=paths[3].name)
    assert resolve_series_info(session, known) == (1, 2)
    other = VideoFile(path="/dl/Y.S02E07.mkv", filename="Y.S02E07.mkv")
    assert resolve_series_info(session, other) == (2, 7)
    assert resolve_series_info(MagicMock(), known) == (1, 3)


def test_parties_ignorees_tant_que_le_fusionne_existe(session, season):
    paths, merged = season
    assert merged_part_paths(session) == {str(paths[1]), str(paths[2])}
    assert drop_stale_remaps(session) == set()
    merged.unlink()
    assert merged_part_paths(session) == set()
    assert drop_stale_remaps(session) == {str(p) for p in paths.values()}
    assert session.exec(select(EpisodeRemapModel)).all() == []


def test_rangement_suit_les_parties(session, season, tmp_path):
    paths, merged = season
    assert purgeable_part_paths(session) == set()
    stored = _store(session, tmp_path, merged)

    assert stored.exists() and not merged.exists()
    links = {
        h.download_path: h.storage_path for h in session.exec(select(HardlinkModel))
    }
    assert links == {str(paths[n]): str(stored) for n in (1, 2)}
    parts = {str(paths[1]), str(paths[2])}
    assert merged_part_paths(session) == parts
    assert purgeable_part_paths(session) == parts


def test_fusionne_renomme_puis_disparu(session, season, tmp_path):
    """Renommé : parties toujours ignorées au scan, mais plus purgeables."""
    paths, merged = season
    stored = _store(session, tmp_path, merged)
    renamed = stored.with_name("renomme.mkv")
    stored.rename(renamed)
    series = SeriesModel(title="X", tvdb_id=9)
    session.add(series)
    session.commit()
    session.add(
        EpisodeModel(
            series_id=series.id,
            season_number=1,
            episode_number=1,
            title="",
            file_path=str(renamed),
        )
    )
    session.commit()
    assert merged_part_paths(session) == {str(paths[1]), str(paths[2])}
    assert purgeable_part_paths(session) == set()
    renamed.unlink()
    assert merged_part_paths(session) == set()


def test_rangement_ordinaire_sans_effet(session, season, tmp_path):
    settle_merged_file(session, tmp_path / "autre.mkv", tmp_path / "s.mkv")
    assert session.exec(select(HardlinkModel)).all() == []
