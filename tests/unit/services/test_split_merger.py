"""Tests : fusion réelle de petites vidéos générées par ffmpeg."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from src.services import split_merger
from src.services.split_merger import (
    TEMP_SUFFIX,
    MergeError,
    merge_parts,
    merged_filename,
    probe_media,
)

pytestmark = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
    reason="ffmpeg non installé",
)


def _clip(path: Path, seconds: float, subs: int = 1, size: str = "160x90") -> Path:
    srt = path.with_suffix(".srt")
    srt.write_text("1\n00:00:00,500 --> 00:00:01,000\nBonjour\n", encoding="utf-8")
    command = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=size={size}:rate=24000/1001",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
    ]  # fmt: skip
    for _ in range(subs):
        command += ["-i", str(srt)]
    command += ["-map", "0:v", "-map", "1:a"]
    for i in range(subs):
        command += ["-map", f"{i + 2}:s", f"-metadata:s:s:{i}", "language=eng"]
    command += ["-t", str(seconds), "-c:v", "mpeg4", "-c:a", "ac3", "-c:s", "srt"]
    subprocess.run([*command, str(path)], check=True, stdin=subprocess.DEVNULL)
    srt.unlink()
    return path


@pytest.fixture
def parts(tmp_path):
    # Apostrophe et accent : la liste ffmpeg doit échapper les noms
    return [
        _clip(tmp_path / "L'été.S01E01.mkv", 8),
        _clip(tmp_path / "L'été.S01E02.mkv", 7, subs=2),
    ]


def test_fusion_conforme(tmp_path, parts):
    sizes = [p.stat().st_size for p in parts]
    output = merge_parts(parts, tmp_path / "out.mkv")
    merged = probe_media(output)
    assert merged.duration == pytest.approx(15, abs=0.5)
    assert [t.kind for t in merged.tracks] == ["video", "audio", "subtitle"]
    assert [p.stat().st_size for p in parts] == sizes
    assert not list(tmp_path.glob(f"*{TEMP_SUFFIX}"))


@pytest.mark.parametrize("cible", ["_check", "_run"])
def test_echec_ne_laisse_rien(tmp_path, parts, monkeypatch, cible):
    if cible == "_check":

        def _refuse(*_):
            raise MergeError("contrôle refusé")

        monkeypatch.setattr(split_merger, "_check", _refuse)
    else:
        real = split_merger._run

        def _partial(command, timeout):
            if command[0] == "ffmpeg":
                Path(command[-1]).write_bytes(b"incomplet")
                return subprocess.CompletedProcess(command, 1, "", "erreur")
            return real(command, timeout)

        monkeypatch.setattr(split_merger, "_run", _partial)
    before = sorted(tmp_path.iterdir())
    with pytest.raises(MergeError):
        merge_parts(parts, tmp_path / "out.mkv")
    assert sorted(tmp_path.iterdir()) == before


def test_controle_detecte_un_fichier_tronque(tmp_path, parts):
    """Le contrôle refuse un résultat plus court que la somme des parties."""
    probes = [probe_media(p) for p in parts]
    kept, _ = split_merger.common_tracks(probes)
    with pytest.raises(MergeError, match="durée inattendue"):
        split_merger._check(parts[0], probes, [8.0, 7.0], kept)


def test_refus_definition_differente(tmp_path, parts):
    other = _clip(tmp_path / "x.S01E03.mkv", 2, size="320x180")
    with pytest.raises(MergeError, match="mêmes pistes"):
        merge_parts([parts[0], other], tmp_path / "out.mkv")


def test_refus_espace_insuffisant(tmp_path, parts, monkeypatch):
    monkeypatch.setattr(
        split_merger.shutil, "disk_usage", lambda _: type("U", (), {"free": 10})()
    )
    with pytest.raises(MergeError, match="espace disque"):
        merge_parts(parts, tmp_path / "out.mkv")


def test_nom_du_fichier_fusionne():
    name = merged_filename(Path("Defiance.S01E13.MULTi.1080p.mkv"), 1, 12)
    assert name == "Defiance.S01E12.FUSION.MULTi.1080p.mkv"
