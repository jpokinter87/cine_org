"""Tests du modèle de l'écran Import (fonction pure build_import_view)."""

from pathlib import Path

from src.core.entities.video import PendingValidation, ValidationStatus, VideoFile
from src.web.import_state import build_import_view

STORAGE = Path("/st")


def _pending(pid, filename, candidates=None, status=ValidationStatus.PENDING, sel=None):
    return PendingValidation(
        id=pid,
        video_file=VideoFile(id=pid, path=Path(f"/dl/{filename}"), filename=filename),
        candidates=candidates or [],
        validation_status=status,
        selected_candidate_id=sel,
    )


def _cand(cid, title, year, source="tmdb", score=90.0):
    return {"id": cid, "title": title, "year": year, "source": source, "score": score}


def _validated(pid, filename, cand):
    return _pending(
        pid, filename, [cand], status=ValidationStatus.VALIDATED, sel=cand["id"]
    )


def _transfer(pending, title, year, rel, is_series=False, season=None, **extra):
    t = {
        "pending": pending,
        "source": pending.video_file.path,
        "destination": STORAGE / rel,
        "new_filename": Path(rel).name,
        "is_series": is_series,
        "title": title,
        "year": year,
    }
    if season is not None:
        t["season_num"] = season
    t.update(extra)
    return t


def _all_items(groups):
    return [item for g in groups for item in g.items]


def test_pending_est_a_arbitrer():
    p = _pending("p1", "Film.Inconnu.2020.mkv", [_cand("1", "Film Inconnu", 2020)])
    view = build_import_view([p], [], None, [], STORAGE)
    items = _all_items(view.to_arbitrate)
    assert [i.pending_id for i in items] == ["p1"]
    assert items[0].status == "arbitrate"
    assert view.counts == {
        "arbitrate": 1,
        "duplicate": 0,
        "ready": 0,
        "preparing": 0,
        "downloading": 0,
    }


def test_valide_dans_le_lot_sans_doublon_est_pret():
    c = _cand("10", "Zootopie 2", 2025, score=97.0)
    v = _validated("v1", "Zootopie.2.2025.mkv", c)
    t = _transfer(v, "Zootopie 2", 2025, "Films/Animation/Z/Zootopie 2 (2025).mkv")
    view = build_import_view([], [v], [t], [], STORAGE)
    items = _all_items(view.ready)
    assert len(items) == 1
    assert items[0].status == "ready"
    assert items[0].destination == "Films/Animation/Z"
    assert items[0].score == 97.0
    assert [g.label for g in view.ready] == ["Zootopie 2 (2025)"]
    assert view.ready_transfers == [t]


def test_doublon_non_tranche_puis_tranche():
    c = _cand("10", "Heat", 1995)
    v = _validated("v1", "Heat.1995.mkv", c)
    t = _transfer(
        v, "Heat", 1995, "Films/Policier/H/Heat (1995).mkv", has_duplicate=True
    )
    view = build_import_view([], [v], [t], [], STORAGE)
    assert [i.status for i in _all_items(view.duplicates)] == ["duplicate"]
    assert view.ready_transfers == []

    t["duplicate_resolution"] = "keep_new"
    view = build_import_view([], [v], [t], [], STORAGE)
    assert _all_items(view.duplicates) == []
    assert [i.status for i in _all_items(view.ready)] == ["ready"]
    assert view.ready_transfers == [t]


def test_valide_absent_du_lot_est_en_preparation():
    c = _cand("10", "Heat", 1995)
    v = _validated("v1", "Heat.1995.mkv", c)
    view = build_import_view([], [v], None, [], STORAGE)
    assert [i.status for i in _all_items(view.preparing)] == ["preparing"]
    assert view.counts["preparing"] == 1
    assert view.ready_transfers == []


def test_episodes_regroupes_par_serie_et_saison():
    c = _cand("81189", "Breaking Bad", 2008, source="tvdb")
    v1 = _validated("e1", "Breaking.Bad.S01E01.mkv", c)
    v2 = _validated("e2", "Breaking.Bad.S01E02.mkv", c)
    v3 = _validated("e3", "Breaking.Bad.S02E01.mkv", c)
    batch = [
        _transfer(
            v,
            "Breaking Bad",
            2008,
            f"Séries/B/Breaking Bad (2008)/Saison 0{s}/{v.id}.mkv",
            is_series=True,
            season=s,
        )
        for v, s in ((v1, 1), (v2, 1), (v3, 2))
    ]
    view = build_import_view([], [v1, v2, v3], batch, [], STORAGE)
    labels = [(g.label, len(g.items)) for g in view.ready]
    assert labels == [
        ("Breaking Bad (2008) · Saison 1", 2),
        ("Breaking Bad (2008) · Saison 2", 1),
    ]


def test_pendings_de_serie_regroupes_par_meilleur_candidat_et_saison():
    c = _cand("81189", "Breaking Bad", 2008, source="tvdb", score=70.0)
    p1 = _pending("p1", "breaking.bad.s03e01.mkv", [c])
    p2 = _pending("p2", "breaking.bad.s03e02.mkv", [c])
    view = build_import_view([p1, p2], [], None, [], STORAGE)
    assert [(g.label, len(g.items)) for g in view.to_arbitrate] == [
        ("Breaking Bad (2008) · Saison 3", 2)
    ]


def test_film_a_son_propre_groupe():
    p = _pending("p1", "Heat.1995.mkv", [_cand("1", "Heat", 1995)])
    view = build_import_view([p], [], None, [], STORAGE)
    assert [g.label for g in view.to_arbitrate] == ["Heat.1995.mkv"]


def test_telechargements_en_cours_comptes():
    view = build_import_view([], [], None, ["a.mkv — 40 %"], STORAGE)
    assert view.downloading == ["a.mkv — 40 %"]
    assert view.counts["downloading"] == 1


def test_lot_contenant_un_pending_plus_valide_est_ignore():
    """Un élément du lot dont le pending n'est plus VALIDATED ne compte pas."""
    c = _cand("10", "Heat", 1995)
    v = _validated("v1", "Heat.1995.mkv", c)
    t = _transfer(v, "Heat", 1995, "Films/Policier/H/Heat (1995).mkv")
    view = build_import_view([], [], [t], [], STORAGE)
    assert view.ready_transfers == []
    assert view.counts["ready"] == 0
