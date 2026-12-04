"""N7 (round 3) — Fusion : deux copies absorbées de S01E01, toutes deux meilleures
que celle du récipiendaire.

Après le correctif M2 (9cf928c), chaque copie absorbée est en conflit avec le même
épisode récipiendaire et chacune est jugée « absorbed » face à lui : les deux sont
rattachées au récipiendaire. Attendu : un seul S01E01 sous R (la meilleure copie),
l'autre retirée comme perdante. Un échec = doublon d'épisode créé par la fusion.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "tests" / "unit"))
from test_series_merge import _make_episode, _make_series, _service, session  # noqa: F401,E402

from sqlmodel import select  # noqa: E402
from src.infrastructure.persistence.models import EpisodeModel  # noqa: E402


def test_merge_two_better_absorbed_copies(session, tmp_path):  # noqa: F811
    storage = tmp_path / "storage"
    storage.mkdir()
    rec = _make_series(session, title="Doctor Who", tvdb_id=None, tmdb_id=57243)
    absb = _make_series(session, title="Doctor Who (2005)", tvdb_id=78804, tmdb_id=57243)
    paths = {}
    for name, size in (("r.mkv", 1), ("a1.mkv", 2), ("a2.mkv", 3)):
        f = storage / name
        f.write_text("x" * size)
        paths[name] = str(f)
    _make_episode(session, rec.id, 1, 1, file_path=paths["r.mkv"], resolution="720x576",
                  codec_video="x264", file_size_bytes=100)
    _make_episode(session, absb.id, 1, 1, file_path=paths["a1.mkv"],
                  resolution="1920x1080", codec_video="x265", file_size_bytes=2_000_000_000)
    _make_episode(session, absb.id, 1, 1, file_path=paths["a2.mkv"],
                  resolution="3840x2160", codec_video="x265", file_size_bytes=4_000_000_000)

    _service(session, tmp_path).merge(rec.id, absb.id)

    eps = session.exec(select(EpisodeModel).where(EpisodeModel.series_id == rec.id)).all()
    print("épisodes sous R :", [(e.season_number, e.episode_number, Path(e.file_path).name) for e in eps])
    assert len(eps) == 1
