"""Regroupement des liens d'une série restés dans son dossier sans année."""

import os
from pathlib import Path

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from src.core.entities.media import Episode, Series
from src.infrastructure.persistence.models import EpisodeModel, SeriesModel
from src.services.series_year_folder import regroup_yearless_links
from src.services.transfer_persistence import persist_transfers


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture
def leaf(tmp_path) -> Path:
    """Subdivision de la zone vidéo qui contient les dossiers de séries."""
    path = tmp_path / "video" / "Series" / "TV" / "E-F"
    path.mkdir(parents=True)
    return path


def _add_series(session: Session, year: int | None = 2015, tvdb_id: int = 1) -> int:
    series = SeriesModel(tvdb_id=tvdb_id, title="The Expanse", year=year)
    session.add(series)
    session.commit()
    return series.id


def _add_link(
    session: Session | None,
    series_id: int | None,
    folder: Path,
    season: int,
    episode: int,
) -> Path:
    """Crée une vidéo, son lien et, si une série est donnée, sa fiche."""
    root = folder.parents[4]
    name = f"{folder.name} - S{season:02d}E{episode:02d} - Titre - FR x264 720p.mkv"
    storage = root / "storage" / f"{series_id}-{folder.name}" / name
    storage.parent.mkdir(parents=True, exist_ok=True)
    storage.write_text("vidéo")
    link = folder / f"Saison {season:02d}" / name
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(storage)
    if series_id is not None:
        session.add(
            EpisodeModel(
                series_id=series_id,
                season_number=season,
                episode_number=episode,
                title="Titre",
                file_path=str(storage),
                symlink_path=str(link),
            )
        )
        session.commit()
    return link


def _links(session: Session, series_id: int) -> list[Path]:
    episodes = session.exec(
        select(EpisodeModel)
        .where(EpisodeModel.series_id == series_id)
        .order_by(EpisodeModel.season_number, EpisodeModel.episode_number)
    ).all()
    return [Path(e.symlink_path) for e in episodes]


def test_reverse_les_anciens_liens_dans_le_dossier_avec_annee(session, leaf):
    sid = _add_series(session)
    old = _add_link(session, sid, leaf / "The Expanse", 1, 1)
    target = os.readlink(old)
    recent = _add_link(session, sid, leaf / "The Expanse (2015)", 6, 1)

    assert regroup_yearless_links(session, sid) == 1

    moved, kept = _links(session, sid)
    assert moved == (
        leaf
        / "The Expanse (2015)"
        / "Saison 01"
        / "The Expanse (2015) - S01E01 - Titre - FR x264 720p.mkv"
    )
    assert os.readlink(moved) == target and moved.exists()
    assert kept == recent
    assert not (leaf / "The Expanse").exists()


def test_ne_fait_rien_sans_dossier_avec_annee(session, leaf):
    sid = _add_series(session)
    old = _add_link(session, sid, leaf / "The Expanse", 1, 1)

    assert regroup_yearless_links(session, sid) == 0
    assert _links(session, sid) == [old] and old.is_symlink()


def test_ne_fait_rien_si_annee_inconnue(session, leaf):
    sid = _add_series(session, year=None)
    old = _add_link(session, sid, leaf / "The Expanse", 1, 1)
    _add_link(session, sid, leaf / "The Expanse (2015)", 6, 1)

    assert regroup_yearless_links(session, sid) == 0
    assert old.is_symlink()


def test_laisse_les_liens_d_un_homonyme(session, leaf):
    """Dark Matter (2015) et (2024) : l'appartenance vient de la fiche, pas du titre."""
    homonyme = _add_series(session, year=2024, tvdb_id=2)
    autre = _add_link(session, homonyme, leaf / "The Expanse", 1, 1)
    hors_base = _add_link(None, None, leaf / "The Expanse", 1, 2)
    sid = _add_series(session)
    _add_link(session, sid, leaf / "The Expanse", 1, 3)
    _add_link(session, sid, leaf / "The Expanse (2015)", 6, 1)

    assert regroup_yearless_links(session, sid) == 1
    assert autre.is_symlink() and hors_base.is_symlink()
    assert _links(session, homonyme) == [autre]


def test_n_ecrase_pas_un_lien_deja_present(session, leaf):
    sid = _add_series(session)
    old = _add_link(session, sid, leaf / "The Expanse", 1, 1)
    present = _add_link(None, None, leaf / "The Expanse (2015)", 1, 1)
    target = os.readlink(present)
    _add_link(session, sid, leaf / "The Expanse (2015)", 6, 1)

    assert regroup_yearless_links(session, sid) == 0
    assert old.is_symlink() and os.readlink(present) == target
    assert _links(session, sid)[0] == old


def test_echec_en_base_laisse_les_anciens_liens(session, leaf, monkeypatch):
    sid = _add_series(session)
    old = _add_link(session, sid, leaf / "The Expanse", 1, 1)
    _add_link(session, sid, leaf / "The Expanse (2015)", 6, 1)

    def echec():
        raise RuntimeError("base verrouillée")

    with monkeypatch.context() as m:
        m.setattr(session, "commit", echec)
        assert regroup_yearless_links(session, sid) == 0

    assert old.is_symlink()
    assert not (leaf / "The Expanse (2015)" / "Saison 01").exists()
    assert _links(session, sid)[0] == old


def test_transfert_d_une_nouvelle_saison_regroupe_la_serie(session, leaf):
    sid = _add_series(session)
    _add_link(session, sid, leaf / "The Expanse", 1, 1)
    new = _add_link(None, None, leaf / "The Expanse (2015)", 6, 1)

    series_ids, failures = persist_transfers(
        session,
        [
            {
                "is_series": True,
                "series": Series(tvdb_id=1, title="The Expanse", year=2015),
                "episode": Episode(season_number=6, episode_number=1, title="Titre"),
                "destination": Path(os.readlink(new)),
                "symlink_destination": new,
            }
        ],
    )

    assert (series_ids, failures) == ({sid}, [])
    assert {p.parent.parent.name for p in _links(session, sid)} == {
        "The Expanse (2015)"
    }
    assert not (leaf / "The Expanse").exists()
