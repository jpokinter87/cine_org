"""N3 — Fusion de séries : la fiche absorbée contient deux fois S01E01.

Avant le lot 2 : les deux copies absorbées étaient en conflit avec S01E01 du
récipiendaire et réglées. Après : `matched_recipient_ids` n'autorise qu'un
conflit par épisode du récipiendaire ; la 2e copie n'est ni en conflit ni
rattachée (sa clé est dans conflict_by_key), reste sur la fiche absorbée, et
la suppression de celle-ci viole la FK (PRAGMA foreign_keys=ON, lot 2).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "tests" / "unit"))
from test_series_merge import _make_episode, _make_series, _service, session  # noqa: F401,E402

from sqlmodel import select  # noqa: E402
from src.infrastructure.persistence.models import EpisodeModel, SeriesModel  # noqa: E402


def test_merge_with_duplicate_absorbed_episode(session, tmp_path):  # noqa: F811
    storage = tmp_path / "storage"; storage.mkdir()
    rec = _make_series(session, title="Doctor Who", tvdb_id=None, tmdb_id=57243)
    absb = _make_series(session, title="Doctor Who (2005)", tvdb_id=78804, tmdb_id=57243)
    files = []
    for name in ("r.mkv", "a1.mkv", "a2.mkv"):
        f = storage / name; f.write_text("x"); files.append(f)
    _make_episode(session, rec.id, 1, 1, file_path=str(files[0]))
    _make_episode(session, absb.id, 1, 1, file_path=str(files[1]))
    _make_episode(session, absb.id, 1, 1, file_path=str(files[2]))

    _service(session, tmp_path).merge(rec.id, absb.id)

    assert session.get(SeriesModel, absb.id) is None
    orphans = session.exec(select(EpisodeModel).where(EpisodeModel.series_id == absb.id)).all()
    assert orphans == []
