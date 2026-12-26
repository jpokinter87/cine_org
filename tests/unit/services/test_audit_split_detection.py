"""Audit M11 : détection des saisons mal découpées et robustesse de la fusion."""

import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from src.core.entities.video import PendingValidation, ValidationStatus, VideoFile
from src.core.ports.api_clients import SearchResult
from src.infrastructure.persistence.models import EpisodeRemapModel
from src.services import series_year_folder, split_merger
from src.services.anomaly_detector import AnomalyDetector, _parse_name
from src.services.episode_remap import drop_stale_remaps
from src.services.season_split import _outside_season_files


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


def _entry(name, selected=None, source="tvdb"):
    entry = PendingValidation(
        id=name,
        video_file=VideoFile(path=Path("/dl") / name, filename=name),
        validation_status=ValidationStatus.PENDING,
    )
    if selected:
        entry.validation_status = ValidationStatus.VALIDATED
        entry.selected_candidate_id = selected
        entry.candidates = [SearchResult(id=selected, title="Dark", source=source)]
    return entry


def _detector(session, results, counts):
    tvdb = SimpleNamespace(
        search=AsyncMock(return_value=results),
        get_season_episode_count=AsyncMock(side_effect=lambda i, s: counts[i]),
        get_all_episodes=AsyncMock(return_value=[]),
    )
    return AnomalyDetector(session, tvdb, MagicMock())


def _result(id_, title, **extra):
    return SearchResult(id=id_, title=title, source="tvdb", **extra)


NAMES = [f"Dark.S01E0{n}.mkv" for n in (1, 2, 3)]


@pytest.mark.asyncio
async def test_saison_validee_a_la_main_reste_controlee(session):
    detector = _detector(session, [_result("7", "Dark")], {"7": 2})
    entries = [_entry(n, "7") for n in NAMES]
    (group,) = await detector.find_excess_episode_groups([], entries)
    assert group.episode_numbers == [3]
    assert group.season_pending_ids == set(NAMES)


@pytest.mark.asyncio
async def test_choix_d_une_autre_serie_respecte(session):
    detector = _detector(session, [_result("7", "Dark")], {"7": 2})
    entries = [_entry(n, "99") for n in NAMES]
    assert await detector.find_excess_episode_groups([], entries) == []


@pytest.mark.asyncio
async def test_homonyme_retenu_par_l_utilisateur(session):
    homonyms = [_result("7", "Dark", year=2015), _result("8", "Dark", year=2024)]
    detector = _detector(session, homonyms, {"7": 13, "8": 2})
    entries = [_entry(n, "8") for n in NAMES]
    (group,) = await detector.find_excess_episode_groups([], entries)
    assert group.tvdb_id == 8


@pytest.mark.asyncio
async def test_titre_original_compare(session):
    result = _result("7", "Obscurité", original_title="Dark")
    detector = _detector(session, [result], {"7": 2})
    entries = [_entry(n) for n in NAMES]
    assert len(await detector.find_excess_episode_groups(entries)) == 1


def test_dossier_commun_a_plusieurs_series(tmp_path):
    for name in (
        "Dark.S01E01.mkv",
        "Dark.S01E02.mkv",
        "Dark.S01E01.SAMPLE.mkv",
        "Lost.S01E01.mkv",
    ):
        (tmp_path / name).touch()
    outside = _outside_season_files(
        tmp_path, 1, {tmp_path / "Dark.S01E01.mkv"}, _parse_name
    )
    assert [p.name for p in outside] == ["Dark.S01E02.mkv"]


@pytest.mark.parametrize(
    "output", ["", '{"format": {"duration": "N/A"}, "streams": []}']
)
def test_reponse_ffprobe_inexploitable(monkeypatch, output):
    monkeypatch.setattr(
        split_merger,
        "_run",
        lambda *_: subprocess.CompletedProcess([], 0, stdout=output, stderr=""),
    )
    with pytest.raises(split_merger.MergeError):
        split_merger.probe_media(Path("a.mkv"))


def test_stockage_demonte_ne_fait_rien_oublier(session, tmp_path):
    source = tmp_path / "partie.mkv"
    source.touch()
    mount = tmp_path / "nas"
    mount.mkdir()
    session.add(
        EpisodeRemapModel(
            source_path=str(source),
            tvdb_id=1,
            source_season=1,
            source_episode=1,
            target_season=1,
            target_episode=1,
            merged_path=str(tmp_path / "fusion.mkv"),
            storage_path=str(mount / "Séries" / "X" / "fusion.mkv"),
        )
    )
    session.commit()
    assert drop_stale_remaps(session) == set()

    # Stockage revenu, fichier vraiment supprimé : le redécoupage est oublié
    (mount / "Films").mkdir()
    assert drop_stale_remaps(session) == {str(source)}
    assert session.exec(select(EpisodeRemapModel)).all() == []


def test_regroupement_ne_leve_jamais(tmp_path, monkeypatch):
    old = tmp_path / "Dark" / "Saison 01" / "Dark - S01E01.mkv"
    new = tmp_path / "Dark (2017)" / "Saison 01" / "Dark (2017) - S01E02.mkv"
    for link in (old, new):
        link.parent.mkdir(parents=True)
        link.symlink_to(tmp_path / "cible.mkv")
    broken = MagicMock()
    broken.get.return_value = SimpleNamespace(year=2017, title="Dark")
    broken.exec.return_value.all.return_value = [
        SimpleNamespace(symlink_path=str(p)) for p in (old, new)
    ]
    broken.commit.side_effect = RuntimeError("base verrouillée")
    monkeypatch.setattr(Path, "unlink", MagicMock(side_effect=OSError("NAS")))
    assert series_year_folder.regroup_yearless_links(broken, 1) == 0
