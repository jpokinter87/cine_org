"""Tests du dédoublonnage de dossiers de séries (SeriesDeduplicator).

Couvre surtout la logique de décision pure `decide_group` — le cœur de sécurité :
on ne supprime jamais un dossier *avec* année au profit d'un *sans* année, on
préserve les remakes, et on n'enlève que les dossiers sans perte d'épisode.
"""

import os
from pathlib import Path

from sqlmodel import Session, SQLModel, create_engine, select

from src.infrastructure.persistence.models import EpisodeModel, SeriesModel
from src.services.series_dedup import (
    FolderInfo,
    SeriesDeduplicator,
    decide_group,
)


def _f(name: str, year, eps, newest=0.0) -> FolderInfo:
    return FolderInfo(
        path=Path(f"/x/{name}"),
        year=year,
        episodes=set(eps),
        n_videos=len(eps),
        newest=newest,
    )


def test_remake_distinct_years_is_skipped():
    # Deux années réelles distinctes = séries différentes -> on garde tout.
    d = decide_group(
        "le prisonnier",
        [_f("Le Prisonnier (1967)", 1967, {"S01E01"}), _f("Le Prisonnier (2009)", 2009, {"S01E01"})],
    )
    assert d.status == "SKIP_REMAKE"
    assert d.removable == []


def test_all_yearless_is_skipped_no_anchor():
    d = decide_group(
        "monster",
        [_f("Monster", None, {"S01E01"}), _f("Monster", None, {"S01E01"})],
    )
    assert d.status == "SKIP_NOYEAR"
    assert d.removable == []


def test_yearless_subset_is_removable():
    keeper = _f("Orphan Black (2013)", 2013, {f"S0{s}E0{e}" for s in (1, 2) for e in range(1, 6)})
    residue = _f("Orphan Black", None, {"S01E01", "S01E02"})
    d = decide_group("orphan black", [keeper, residue])
    assert d.status == "CLEAN"
    assert d.keeper is keeper
    assert d.removable == [residue]


def test_empty_yearless_is_removable():
    keeper = _f("White Lines (2020)", 2020, {"S01E01"})
    residue = _f("White Lines", None, set())
    d = decide_group("white lines", [keeper, residue])
    assert d.status == "CLEAN"
    assert d.removable == [residue]


def test_yearless_with_unique_episode_is_flagged_not_removed():
    # Cas Mr. Robot : le sans-année contient S02E02 absent du dossier (2015).
    keeper = _f("Mr. Robot (2015)", 2015, {"S01E01", "S01E02"})
    residue = _f("Mr. Robot", None, {"S02E02"})
    d = decide_group("mr robot", [keeper, residue])
    assert d.status == "PARTIAL_FLAG"
    assert d.removable == []
    assert residue in d.flagged


def test_dark_matter_trap_year_folder_never_removed_for_yearless():
    # PIÈGE : Dark Matter (2024) est un show DIFFÉRENT du sans-année (2015).
    # Ses S01E0x ⊆ ceux du sans-année par coïncidence — on ne doit PAS supprimer
    # le dossier (2024). Le keeper doit être le dossier AVEC année.
    yearless = _f("Dark Matter", None, {f"S01E0{e}" for e in range(1, 10)} | {"S02E01"})
    year2024 = _f("Dark Matter (2024)", 2024, {f"S01E0{e}" for e in range(1, 10)})
    d = decide_group("dark matter", [yearless, year2024])
    assert d.keeper is year2024
    assert year2024 not in d.removable
    # le sans-année (plus complet) n'est pas un sous-ensemble du keeper -> flag
    assert d.status == "PARTIAL_FLAG"
    assert yearless in d.flagged
    assert d.removable == []


def test_same_year_duplicate_keeps_most_recent_files():
    # FROM/From : même année, mêmes épisodes -> garder les fichiers les + récents.
    older = _f("FROM (2022)", 2022, {"S01E01", "S01E02"}, newest=1000.0)
    newer = _f("From (2022)", 2022, {"S01E01", "S01E02"}, newest=2000.0)
    d = decide_group("from", [older, newer])
    assert d.status == "CLEAN"
    assert d.keeper is newer
    assert d.removable == [older]


def test_same_year_split_with_unique_episodes_is_flagged():
    # Atiye : deux dossiers même année mais épisodes différents (S03 dans l'un).
    big = _f("Atiye (2019)", 2019, {f"S0{s}E01" for s in (1, 2)}, newest=1000.0)
    small = _f("Atiye (2019)", 2019, {"S03E01"}, newest=2000.0)
    d = decide_group("atiye", [big, small])
    assert d.keeper is big  # plus complet, même si moins récent
    assert small in d.flagged
    assert d.removable == []


def _make_episode(s, e, file_path, symlink_path, series_id):
    return EpisodeModel(
        series_id=series_id,
        season_number=s,
        episode_number=e,
        title=f"S{s:02d}E{e:02d}",
        file_path=str(file_path),
        symlink_path=str(symlink_path),
    )


def test_execute_consolidates_video_only_and_leaves_storage(tmp_path: Path):
    storage = tmp_path / "storage"
    video = tmp_path / "video"
    sandbox = tmp_path / "sandbox"

    # Cibles storage (jamais modifiées par la consolidation)
    stor = storage / "Series" / "TV" / "H"
    stor.mkdir(parents=True)
    targets = {}
    for s, e in [(1, 1), (1, 2), (2, 1)]:
        t = stor / f"hard_s{s}e{e}.mkv"
        t.write_bytes(b"\x00" * 10)
        targets[(s, e)] = t

    # Keeper video : Hard (2008) — S02E01
    keep = video / "Series" / "TV" / "H" / "Hard (2008)" / "Saison 02"
    keep.mkdir(parents=True)
    keep_link = keep / "Hard (2008) - S02E01 - K - MULTi.mkv"
    keep_link.symlink_to(targets[(2, 1)])
    # Source video sans année : Hard — S01E01, S01E02 (disjoints)
    src = video / "Series" / "TV" / "H" / "Hard" / "Saison 01"
    src.mkdir(parents=True)
    src_links = {}
    for e in (1, 2):
        link = src / f"Hard - S01E0{e} - T - MULTi.mkv"
        link.symlink_to(targets[(1, e)])
        src_links[e] = link

    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(SeriesModel(id=1, title="Hard", year=2008))
        session.add(_make_episode(2, 1, targets[(2, 1)], keep_link, 1))
        session.add(_make_episode(1, 1, targets[(1, 1)], src_links[1], 1))
        session.add(_make_episode(1, 2, targets[(1, 2)], src_links[2], 1))
        session.commit()

        dedup = SeriesDeduplicator(storage, video, sandbox)
        plan = dedup.build_plan()
        assert any(d.title == "hard" and d.status == "PARTIAL_FLAG" for d in plan.video)

        result = dedup.execute(plan, session, dry_run=False)

        # Source video supprimée, symlinks reversés+renommés dans le keeper
        assert not (video / "Series" / "TV" / "H" / "Hard").exists()
        new1 = (
            video / "Series" / "TV" / "H" / "Hard (2008)" / "Saison 01"
            / "Hard (2008) - S01E01 - T - MULTi.mkv"
        )
        assert new1.is_symlink() and os.readlink(new1) == str(targets[(1, 1)])
        # Storage : INTACT (aucun fichier déplacé/supprimé)
        assert all(t.exists() for t in targets.values())
        # Base : symlink_path repointés
        session.expire_all()
        paths = {e.symlink_path for e in session.exec(select(EpisodeModel)).all()}
        assert str(new1) in paths and str(src_links[1]) not in paths
        assert result.moved == 2 and result.db_updated == 2
        assert result.manifest_path is not None and result.manifest_path.exists()
