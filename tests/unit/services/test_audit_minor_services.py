"""Audit C2, m1, m2, m4, m5, m10 et I2 : cas limites des services."""

import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from src.infrastructure.persistence.models import (
    EpisodeRemapModel,
    MovieModel,
    PendingValidationModel,
    VideoFileModel,
)
from src.services import split_merger
from src.services.download_guard import DownloadGuard
from src.services.duplicate_detector import DuplicateDetector, _normalize_title
from src.services.episode_remap import drop_stale_remaps
from src.services.season_split import _within_tolerance, propose_split, solve_split
from src.services.split_merger import MergeError, merge_parts, probe_media
from src.web.routes.workflow import _prune_queue, _split_queue

needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="ffmpeg non installé",
)


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


# ── C2 : saison sans solution ──


def test_longue_saison_sans_solution_reste_rapide():
    start = time.perf_counter()
    assert solve_split([5.0] * 47 + [99.0], [7.0] * 33) == []
    assert time.perf_counter() - start < 2


# ── m1 : la purge de la file ne vide pas la table des fichiers ──


def test_purge_de_la_file_epargne_les_autres_fichiers(session):
    for name in ("import.mkv", "disparu.mkv"):
        session.add(VideoFileModel(path=f"/v/{name}", filename=name))
    session.commit()
    session.add(PendingValidationModel(video_file_id=2))
    session.commit()
    assert _prune_queue(session, []) == 1
    assert [f.filename for f in session.exec(select(VideoFileModel))] == ["import.mkv"]


# ── m2 : téléchargements illisibles ou vides ──


def test_fichier_disparu_pendant_le_scan(tmp_path):
    assert "illisible" in DownloadGuard(None).check(tmp_path / "parti.mkv")


@pytest.mark.parametrize("name", ["vide.mkv", "vide.avi"])
def test_fichier_vide_est_incomplet(tmp_path, name):
    (tmp_path / name).touch()
    assert DownloadGuard(None).check(tmp_path / name)


# ── m4 : noms de fichiers ──


def test_retour_a_la_ligne_refuse_dans_la_liste():
    probe = split_merger.MediaProbe(Path("/v/a\nb.mkv"), 10, 0.04, ())
    with pytest.raises(MergeError, match="retour à la ligne"):
        split_merger._concat_list([probe], [10])


def test_chemin_relatif_commencant_par_un_tiret(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert split_merger.media_url(Path("-y.mkv")) == f"file:{tmp_path}/-y.mkv"


# ── m5 : découpage ──


def test_tolerance_reduite_sur_un_episode_tres_court():
    assert not _within_tolerance(8, 5)
    assert _within_tolerance(6, 5)
    assert _within_tolerance(26, 22)


def test_speciaux_non_redecoupes():
    assert "spéciaux" in propose_split(0, [], [], lambda _: (0, 1)).reason


def test_lien_casse_au_nom_du_fichier_fusionne(tmp_path):
    output = tmp_path / "out.mkv"
    output.symlink_to(tmp_path / "absent.mkv")
    with pytest.raises(MergeError, match="existe déjà"):
        merge_parts([], output)


def test_renumerotation_oubliee_quand_toute_la_saison_est_partie(session, tmp_path):
    (tmp_path / "autre.txt").touch()
    for number in (1, 2):
        session.add(
            EpisodeRemapModel(
                source_path=str(tmp_path / f"E{number}.mkv"),
                tvdb_id=1,
                source_season=1,
                source_episode=number,
                target_season=1,
                target_episode=number,
            )
        )
    session.commit()
    # Il reste un fichier de la saison : tout est gardé
    (tmp_path / "E2.mkv").touch()
    assert drop_stale_remaps(session) == set()
    (tmp_path / "E2.mkv").unlink()
    assert len(drop_stale_remaps(session)) == 2


# ── m10 : file, homonymes, doublons ──


def _file(path, size):
    video_file = SimpleNamespace(path=Path(path), size_bytes=size)
    return SimpleNamespace(video_file=video_file)


def test_fichier_remplace_au_meme_chemin_reanalyse():
    kept, new = _split_queue([_file("/d/a.mkv", 1)], [_file("/d/a.mkv", 2)], True)
    assert (len(kept), len(new)) == (0, 1)
    kept, new = _split_queue([_file("/d/a.mkv", 2)], [_file("/d/a.mkv", 2)], True)
    assert (len(kept), len(new)) == (1, 0)


def test_article_elide_ignore_dans_les_titres():
    assert _normalize_title("L'Avare") == _normalize_title("L’Avare") == "avare"


def test_plage_d_episodes_du_dossier_existant(tmp_path):
    (tmp_path / "Dark (2017) - S01E01-E03 - FR.mkv").touch()
    episodes = DuplicateDetector._collect_existing_episodes(tmp_path)
    assert episodes == {"S01E01", "S01E02", "S01E03"}


# ── m8 : colonne JSON abîmée ──


def test_colonne_json_abimee_ne_leve_pas():
    movie = MovieModel(title="X", genres_json="[", cast_json='{"a": 1}')
    assert movie.genres == []
    assert movie.cast == []


# ── I2, m5 : fusion réelle avec polices et départ décalé ──


def _clip(path: Path, *, font: str = "", offset: float = 0) -> Path:
    command = [
        *("ffmpeg", "-v", "error", "-y"),
        *("-f", "lavfi", "-i", "testsrc=size=160x90:rate=25"),
        *("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000"),
        *("-t", "6", "-c:v", "mpeg2video", "-c:a", "ac3"),
    ]
    if font:
        attached = path.parent / font
        attached.write_bytes(b"police")
        command += ["-attach", str(attached), "-metadata:s:t", "mimetype=font/ttf"]
    if offset:
        command += ["-output_ts_offset", str(offset)]
    subprocess.run([*command, str(path)], check=True, stdin=subprocess.DEVNULL)
    return path


@needs_ffmpeg
def test_polices_de_toutes_les_parties_gardees(tmp_path):
    first = _clip(tmp_path / "E01.mkv", font="a.ttf")
    second = _clip(tmp_path / "E02.mkv", font="b.ttf")
    merged = probe_media(merge_parts([first, second], tmp_path / "out.mkv"))
    assert [name for _, name in merged.attachments] == ["a.ttf", "b.ttf"]


@needs_ffmpeg
def test_partie_dont_l_horloge_ne_part_pas_de_zero(tmp_path):
    parts = [_clip(tmp_path / f"E0{n}.ts", offset=30) for n in (1, 2)]
    assert probe_media(parts[0]).start > 20
    merged = probe_media(merge_parts(parts, tmp_path / "out.mkv"))
    assert merged.duration == pytest.approx(12, abs=0.5)
