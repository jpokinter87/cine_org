"""P8 — M11 : `_check` lève `ValueError` (max vide) + `AnomalyDetector` écarte `1x01`.

1. Dans `src/services/split_merger.py:234`, `max(b - a for a, b in zip(times, times[1:]))`
   lève `ValueError` au lieu de `MergeError` si `len(times) == 1` avec `times[0] == joint`.
2. Dans `src/services/anomaly_detector.py:183-188`, le filtre `"s01e01" not in filename.lower()`
   écarte l'épisode 1 nommé `Show.1x01.mkv`, l'excluant de `group.season_pendings`
   (ce qui casse `propose_split` et le laisse hors du garde-fou anti-rangement).
Un échec = `ValueError` non convertie en `MergeError` ou épisode `1x01` écarté.
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.entities.video import PendingValidation, ValidationStatus, VideoFile
from src.services.anomaly_detector import AnomalyDetector
from src.services.split_merger import MediaProbe, MergeError, Track, _check


def test_split_merger_check_converts_single_timestamp_to_merge_error():
    probe = MediaProbe(
        path=Path("a.mkv"),
        duration=100.0,
        frame_seconds=0.04,
        tracks=(Track(0, "video", ("video", "h264"), "vid"),),
    )
    merged_probe = MediaProbe(
        path=Path("o.mkv"),
        duration=200.0,
        frame_seconds=0.04,
        tracks=probe.tracks,
    )
    with (
        patch("src.services.split_merger.probe_media", return_value=merged_probe),
        patch("src.services.split_merger._video_times", return_value=[100.0]),
    ):
        with pytest.raises(MergeError):
            _check(Path("o.mkv"), [probe, probe], [100.0, 100.0], list(probe.tracks))


def test_anomaly_detector_keeps_episode_1_named_1x01(tmp_path: Path):
    p1 = PendingValidation(
        id="1",
        validation_status=ValidationStatus.PENDING,
        video_file=VideoFile(
            id="1", path=tmp_path / "Show.1x01.mkv", filename="Show.1x01.mkv"
        ),
    )
    p2 = PendingValidation(
        id="2",
        validation_status=ValidationStatus.PENDING,
        video_file=VideoFile(
            id="2", path=tmp_path / "Show.1x02.mkv", filename="Show.1x02.mkv"
        ),
    )
    p3 = PendingValidation(
        id="3",
        validation_status=ValidationStatus.PENDING,
        video_file=VideoFile(
            id="3", path=tmp_path / "Show.1x03.mkv", filename="Show.1x03.mkv"
        ),
    )

    tvdb = MagicMock()
    tvdb.search = AsyncMock(
        return_value=[SimpleNamespace(id="100", title="Show", year=2020)]
    )
    tvdb.get_season_episode_count = AsyncMock(return_value=2)
    tvdb.get_all_episodes = AsyncMock(return_value=[])

    detector = AnomalyDetector(
        session=MagicMock(), pending_repo=MagicMock(), tvdb_client=tvdb
    )
    with (
        patch("src.services.anomaly_detector.find_remap", return_value=None),
        patch.object(detector, "_override_count", return_value=0),
        patch.object(detector, "_count_validated_seasons", return_value=0),
    ):
        groups = asyncio.run(detector.find_excess_episode_groups(pendings=[p1, p2, p3]))

    assert len(groups) == 1
    ids = groups[0].season_pending_ids
    print("season_pending_ids détectés :", sorted(ids))
    assert "1" in ids, (
        "l'épisode 1 nommé Show.1x01.mkv a été écarté par le filtre s01e01"
    )
