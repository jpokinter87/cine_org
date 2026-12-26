"""Tests : recherche des épisodes livrés en plusieurs parties."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.core.entities.video import PendingValidation, VideoFile
from src.core.value_objects.media_info import MediaInfo
from src.services.anomaly_detector import _parse_name
from src.services.season_split import propose_split, solve_split
from src.services.split_merger import MediaProbe, Track

# Durées réelles du pack Defiance S01 (secondes) : pilote coupé en deux
DEFIANCE = [2828, 2577, 2679, 2524, 2628, 2628, 2630, 2602, 2624, 2577, 2612, 2623, 2612]  # fmt: skip
OFFICIAL = [85] + [45] * 11


def _episodes(runtimes):
    return [
        SimpleNamespace(season_number=1, episode_number=n, title=f"T{n}", runtime=r)
        for n, r in enumerate(runtimes, 1)
    ]


def _files(folder: Path, seconds, numbers=None):
    files = []
    for n, duration in zip(numbers or range(1, len(seconds) + 1), seconds, strict=True):
        path = folder / f"Defiance.S01E{n:02d}.mkv"
        path.write_bytes(b"x")
        video = VideoFile(
            path=path,
            filename=path.name,
            media_info=MediaInfo(duration_seconds=duration),
        )
        files.append((n, PendingValidation(id=str(n), video_file=video)))
    return files


def _probe(path: Path, codec="hevc", extra=()):
    tracks = (Track(0, "video", ("video", codec), "vidéo"), *extra)
    return MediaProbe(path=path, duration=1.0, frame_seconds=0.04, tracks=tracks)


def _propose(files, runtimes=OFFICIAL, probe=_probe):
    return propose_split(1, files, _episodes(runtimes), _parse_name, probe)


def test_defiance_une_seule_solution():
    minutes = [s / 60 for s in DEFIANCE]
    assert solve_split(minutes, OFFICIAL) == [(2, *[1] * 11)]


def test_solutions_multiples_et_trois_parties():
    assert len(solve_split([20, 20, 20, 20], [40, 20, 20], limit=5)) == 1
    assert len(solve_split([22, 22, 22], [22, 44], limit=5)) == 1
    assert solve_split([30, 30, 30], [90]) == [(3,)]
    # La partie du milieu peut rejoindre l'un ou l'autre épisode
    assert len(solve_split([40, 4, 40], [42, 42], limit=5)) == 2


def test_proposition_defiance(tmp_path):
    proposal = _propose(_files(tmp_path, DEFIANCE))
    assert proposal.reason == ""
    assert [[s.episode for s in t.sources] for t in proposal.targets] == [
        [1, 2],
        *[[n] for n in range(3, 14)],
    ]
    assert [t.episode for t in proposal.merges] == [1]


@pytest.mark.parametrize(
    ("runtimes", "reason"),
    [
        ([45] * 12, "aucun regroupement"),
        ([85, None, *[45] * 10], "durées officielles"),
    ],
)
def test_refus_selon_tvdb(tmp_path, runtimes, reason):
    proposal = _propose(_files(tmp_path, DEFIANCE), runtimes)
    assert reason in proposal.reason
    assert not proposal.targets


def test_refus_solutions_multiples(tmp_path):
    proposal = _propose(_files(tmp_path, [2400, 240, 2400]), [42, 42])
    assert "plusieurs regroupements" in proposal.reason


def test_refus_trou_de_numerotation(tmp_path):
    files = _files(tmp_path, DEFIANCE[:12], [1, 2, *range(4, 14)])
    assert "trou" in _propose(files).reason


def test_refus_duree_inconnue(tmp_path):
    assert "inconnue" in _propose(_files(tmp_path, [0, *DEFIANCE[1:]])).reason


def test_refus_fichier_deja_range(tmp_path):
    """Un épisode rangé (second lien) n'est plus dans la file : saison incomplète."""
    files = _files(tmp_path, DEFIANCE)
    _, stored = files.pop()
    os.link(stored.video_file.path, tmp_path / "ailleurs.bin")
    assert "déjà rangée" in _propose(files).reason


def test_refus_fichier_hors_file(tmp_path):
    files = _files(tmp_path, DEFIANCE)
    files.pop()
    assert "n'est pas dans la file" in _propose(files).reason


def test_refus_pistes_differentes(tmp_path):
    def probe(path):
        return _probe(path, codec="h264" if "E02" in path.name else "hevc")

    assert "mêmes pistes" in _propose(_files(tmp_path, DEFIANCE), probe=probe).reason


def test_sous_titre_en_trop_signale(tmp_path):
    sdh = Track(1, "subtitle", ("subtitle", "subrip"), "sous-titres eng SDH")

    def probe(path):
        return _probe(path, extra=(sdh,) if "E02" in path.name else ())

    proposal = _propose(_files(tmp_path, DEFIANCE), probe=probe)
    assert not proposal.reason
    assert proposal.dropped_tracks == ["sous-titres eng SDH (dans Defiance.S01E02.mkv)"]
