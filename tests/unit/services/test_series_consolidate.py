"""Tests de la consolidation de séries éclatées (zone video/symlinks uniquement).

Règle : garder le dossier `Titre (Année)`, y reverser les symlinks de l'autre
dossier en ajoutant l'année au titre du fichier, mettre à jour symlink_path en DB.
Le storage n'est jamais modifié (sauf purge de versions explicite).
"""

import os
from pathlib import Path

from sqlmodel import Session, SQLModel, create_engine, select

from src.infrastructure.persistence.models import EpisodeModel, SeriesModel
from src.services.series_dedup import (
    add_year_to_name,
    consolidate_into_year_folder,
    purge_version_duplicates,
)


def test_add_year_to_name_inserts_year_after_title():
    n = "Battlestar Galactica - S00E02 - Mission - MULTi x265 1080p.mkv"
    assert add_year_to_name(n, 2005) == (
        "Battlestar Galactica (2005) - S00E02 - Mission - MULTi x265 1080p.mkv"
    )


def test_add_year_to_name_idempotent_if_already_present():
    n = "Fargo (2014) - S01E01 - Titre - MULTi.mkv"
    assert add_year_to_name(n, 2014) == n


def test_add_year_to_name_unmatched_returns_unchanged():
    assert add_year_to_name("rando.mkv", 2020) == "rando.mkv"


def _ep(series_id, s, e, symlink_path, file_path="/stor/x.mkv"):
    return EpisodeModel(
        series_id=series_id, season_number=s, episode_number=e,
        title=f"S{s:02d}E{e:02d}", file_path=file_path, symlink_path=str(symlink_path),
    )


def test_consolidate_moves_renames_symlinks_and_updates_db(tmp_path):
    storage = tmp_path / "storage"
    storage.mkdir()
    video = tmp_path / "video"
    # Dossier keeper (avec année) : 1 épisode
    keeper = video / "TV" / "B" / "Battlestar Galactica (2005)" / "Saison 02"
    keeper.mkdir(parents=True)
    tgt_keep = storage / "bsg_s02e13.mkv"
    tgt_keep.write_bytes(b"\x00")
    (keeper / "Battlestar Galactica (2005) - S02E13 - Revel - MULTi.mkv").symlink_to(tgt_keep)

    # Dossier sans année : 2 épisodes (disjoints)
    src = video / "TV" / "B" / "Battlestar Galactica" / "Saison 01"
    src.mkdir(parents=True)
    src_links = {}
    for e in (1, 2):
        tgt = storage / f"bsg_s01e0{e}.mkv"
        tgt.write_bytes(b"\x00")
        link = src / f"Battlestar Galactica - S01E0{e} - T - MULTi.mkv"
        link.symlink_to(tgt)
        src_links[e] = (link, tgt)

    keeper_dir = video / "TV" / "B" / "Battlestar Galactica (2005)"
    source_dir = video / "TV" / "B" / "Battlestar Galactica"

    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(SeriesModel(id=77, title="Battlestar Galactica", year=2005))
        session.add(_ep(77, 2, 13, keeper / "Saison 02" / "Battlestar Galactica (2005) - S02E13 - Revel - MULTi.mkv"))
        session.add(_ep(77, 1, 1, src_links[1][0]))
        session.add(_ep(77, 1, 2, src_links[2][0]))
        session.commit()

        res = consolidate_into_year_folder(keeper_dir, source_dir, 2005, session, dry_run=False)

        # source supprimé, symlinks déplacés+renommés dans keeper, cibles inchangées
        assert not source_dir.exists()
        new1 = keeper_dir / "Saison 01" / "Battlestar Galactica (2005) - S01E01 - T - MULTi.mkv"
        assert new1.is_symlink() and os.readlink(new1) == str(src_links[1][1])
        # DB repointée
        session.expire_all()
        paths = {e.symlink_path for e in session.exec(select(EpisodeModel)).all()}
        assert str(new1) in paths
        assert str(src_links[1][0]) not in paths
        assert res.moved == 2 and res.db_updated == 2


def test_consolidate_dedups_when_episode_already_in_keeper(tmp_path):
    # Le résidu contient un épisode DÉJÀ présent dans le keeper -> on supprime le
    # symlink résidu (et sa ligne DB dupliquée), keeper inchangé. Storage intact.
    storage = tmp_path / "storage"
    storage.mkdir()
    tgt = storage / "ep.mkv"
    tgt.write_bytes(b"\x00")

    keeper = tmp_path / "video" / "Show (2020)" / "Saison 01"
    keeper.mkdir(parents=True)
    keep_link = keeper / "Show (2020) - S01E01 - T - MULTi.mkv"
    keep_link.symlink_to(tgt)
    src = tmp_path / "video" / "Show" / "Saison 01"
    src.mkdir(parents=True)
    src_link = src / "Show - S01E01 - T - MULTi.mkv"  # même épisode -> collision
    src_link.symlink_to(tgt)

    keeper_dir = tmp_path / "video" / "Show (2020)"
    source_dir = tmp_path / "video" / "Show"

    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(SeriesModel(id=1, title="Show", year=2020))
        session.add(_ep(1, 1, 1, keep_link))          # ligne keeper
        session.add(_ep(1, 1, 1, src_link))            # ligne résidu (dup)
        session.commit()

        res = consolidate_into_year_folder(keeper_dir, source_dir, 2020, session, dry_run=False)

        assert res.deduped == 1 and res.moved == 0
        assert not source_dir.exists()        # résidu supprimé
        assert keep_link.is_symlink()         # keeper intact
        assert tgt.exists()                   # storage intact
        session.expire_all()
        eps = session.exec(select(EpisodeModel)).all()
        assert len(eps) == 1 and eps[0].symlink_path == str(keep_link)  # dup DB retirée


def test_purge_version_duplicates_removes_fr_symlink_and_storage_keeps_multi(tmp_path):
    storage = tmp_path / "storage" / "S04"
    storage.mkdir(parents=True)
    video = tmp_path / "video" / "Torchwood (2006)" / "Saison 04"
    video.mkdir(parents=True)

    fr_tgt = storage / "Torchwood (2006) - S04E01 - X - FR x265 1080p.mkv"
    multi_tgt = storage / "Torchwood (2006) - S04E01 - X - MULTi x265 1080p.mkv"
    fr_tgt.write_bytes(b"\x00")
    multi_tgt.write_bytes(b"\x00")
    fr_link = video / fr_tgt.name
    multi_link = video / multi_tgt.name
    fr_link.symlink_to(fr_tgt)
    multi_link.symlink_to(multi_tgt)

    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(SeriesModel(id=856, title="Torchwood", year=2006))
        # l'épisode DB pointe (à tort) vers la version FR -> doit être repointé MULTI
        session.add(_ep(856, 4, 1, fr_link, file_path=str(fr_tgt)))
        session.commit()

        res = purge_version_duplicates(
            video.parent.parent, session, keep_tag="MULTi", drop_tag="FR", dry_run=False
        )

        assert not fr_link.exists() and not fr_tgt.exists()  # symlink + source supprimés
        assert multi_link.exists() and multi_tgt.exists()  # MULTI conservé
        session.expire_all()
        ep = session.exec(select(EpisodeModel)).first()
        assert ep.symlink_path == str(multi_link)  # DB repointée vers MULTI
        assert res.deleted_symlinks == 1 and res.deleted_storage == 1
