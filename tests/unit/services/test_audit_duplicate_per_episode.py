"""Audit M13 : chaque épisode est comparé à son propre équivalent."""

import pytest

from src.adapters.cli.batch_builder import _detect_duplicates
from src.services.duplicate_detector import DuplicateDetector


@pytest.fixture
def transfers(tmp_path, monkeypatch):
    monkeypatch.setattr(
        DuplicateDetector,
        "_extract_mediainfo",
        staticmethod(lambda path: DuplicateDetector._MediaInfoResult()),
    )
    season = tmp_path / "video" / "Series" / "Dark (2017)" / "Saison 01"
    season.mkdir(parents=True)
    # Épisode 1 en très bonne qualité, épisode 2 médiocre
    (season / "Dark (2017) - S01E01 - A - 2160p HEVC.mkv").write_bytes(b"x")
    (season / "Dark (2017) - S01E02 - B - 480p XviD.mkv").write_bytes(b"x")
    batch = []
    for n in (1, 2):
        source = tmp_path / f"new{n}.mkv"
        source.write_bytes(b"x")
        batch.append(
            {
                "title": "Dark",
                "year": 2017,
                "is_series": True,
                "source": source,
                "new_filename": f"Dark (2017) - S01E0{n} - X - 1080p x264.mkv",
            }
        )
    return _detect_duplicates(batch, tmp_path / "video")


def test_un_resultat_distinct_par_episode(transfers):
    first, second = (t["duplicate_match"] for t in transfers)
    assert first is not second
    assert [f.path.name[14:20] for f in first.existing_files] == ["S01E01"]
    assert [f.path.name[14:20] for f in second.existing_files] == ["S01E02"]


def test_score_de_l_episode_pas_du_dossier(transfers):
    first, second = (t["duplicate_match"].quality for t in transfers)
    assert first.existing_score > second.existing_score
