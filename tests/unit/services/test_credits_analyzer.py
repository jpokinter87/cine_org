"""Tests de la vérification des candidats par le générique."""

import asyncio
import os
import stat
from dataclasses import replace
from pathlib import Path
from subprocess import TimeoutExpired

import pytest

from src.core.ports.api_clients import SearchResult
from src.services import credits_analyzer as ca
from src.services.credits_analyzer import (
    CreditsCandidate,
    CreditsReader,
    copyright_years,
    decide,
    dubbing_start,
    find_names,
    missing_prerequisites,
    sibling_episodes,
    verify_by_credits,
)

A = ["Mireille Enos", "Joel Kinnaman", "Billy Campbell", "Michelle Forbes"]
# Castings longs, aux noms bien distincts
KONG_1933 = [
    *("Fay Wray", "Robert Armstrong", "Bruce Cabot", "Frank Reicher"),
    *("Sam Hardy", "Noble Johnson", "Steve Clemente", "James Flavin"),
]
KONG_2005 = [
    *("Naomi Watts", "Jack Black", "Adrien Brody", "Thomas Kretschmann"),
    *("Colin Hanks", "Andy Serkis", "Evan Parke", "Jamie Bell"),
]
B = ["Sofie Grabol", "Lars Mikkelsen", "Bjarne Henriksen"]


def _candidate(cid: str, names: list[str]) -> CreditsCandidate:
    return CreditsCandidate(
        SearchResult(id=cid, title="The Killing", source="tvdb"), tuple(names)
    )


class TestDecide:
    """Règle : au moins 2 noms propres, et 2 d'avance sur chaque rival."""

    @pytest.mark.parametrize(
        ("nb_a", "nb_b", "recommande"),
        [
            (2, 0, True),
            (3, 1, True),
            (1, 0, False),
            (2, 1, False),
            (3, 2, False),
            (0, 0, False),
        ],
    )
    def test_threshold_and_lead(self, nb_a, nb_b, recommande):
        verdict = decide(
            [_candidate("a", A), _candidate("b", B)], A[:nb_a] + B[:nb_b] + ["bruit"]
        )
        assert (verdict.recommended is not None) is recommande
        if recommande:
            assert verdict.recommended.candidate.result.id == "a"
            assert verdict.reason == ""
        else:
            assert verdict.reason

    def test_shared_actor_counts_for_nobody(self):
        """Un acteur commun à deux candidats ne départage pas."""
        verdict = decide(
            [
                _candidate("a", ["Lon Chaney Jr", A[0]]),
                _candidate("b", ["Lon Chaney", B[0]]),
            ],
            ["Lon Chaney", A[0]],
        )
        assert verdict.recommended is None
        assert verdict.evidences[0].exclusive == (A[0],)

    def test_single_candidate_follows_same_rule(self):
        assert decide([_candidate("a", A)], A[:2]).recommended is not None
        assert decide([_candidate("a", A)], A[:1]).recommended is None

    @pytest.mark.parametrize(("rival_score", "recommande"), [(100, False), (40, True)])
    def test_equal_rival_without_cast_blocks(self, rival_score, recommande):
        """
        Régression Berlín (2026) : sa fiche n'a pas de casting, et la fiche de
        2023, même franchise, partage ses acteurs.
        """
        known = CreditsCandidate(SearchResult(id="a", title="T", score=95), tuple(A))
        rival = CreditsCandidate(SearchResult(id="b", title="T", score=rival_score))
        verdict = decide([known, rival], A)
        assert (verdict.recommended is not None) is recommande

    def test_reasons_are_distinct(self):
        cands = [_candidate("a", A), _candidate("b", B)]
        reasons = {
            decide(cands, []).reason,
            decide(cands, ["rien d'utile"]).reason,
            decide(cands, A[:1]).reason,
            decide(cands, A + B).reason,
            decide([_candidate("a", [])], A).reason,
        }
        assert len(reasons) == 5


class TestFindNames:
    """Reconnaissance d'un nom complet dans le texte lu."""

    @pytest.mark.parametrize(
        "line",
        [
            "Mireille Enos",
            "SARAH LINDEN    MIREILLE ENOS",
            "Mirellle Enos",
            "MIREILLEENOS",
        ],
    )
    def test_tolerates_ocr_noise(self, line):
        assert find_names(["Mireille Enos"], [line]) == ("Mireille Enos",)

    def test_ignores_accents(self):
        assert find_names(["Gérard Depardieu"], ["GERARD DEPARDIEU"])

    @pytest.mark.parametrize(
        ("name", "line"),
        [
            ("Mireille Enos", "Enos"),  # nom de famille seul
            ("Ann Lee", "Joann Leeds"),  # à cheval sur d'autres mots
            ("Madonna", "Madonna"),  # un seul mot
            ("Jo Li", "Jo Li"),  # trop court
        ],
    )
    def test_rejects_weak_matches(self, name, line):
        assert find_names([name], [line]) == ()

    def test_first_and_last_name_on_two_lines(self):
        """Cas réel : le générique de « Dark Matter » (2024) coupe les noms."""
        lines = ["JENNIFER", "", "CONNELLY"]
        assert find_names(["Jennifer Connelly"], lines) == ("Jennifer Connelly",)

    @pytest.mark.parametrize(
        "lines",
        [
            ["JENNIFER", "Costumes", "CONNELLY"],  # lignes non voisines
            ["Jennifer Lopez", "Connelly Smith"],  # deux autres personnes
        ],
    )
    def test_two_lines_must_hold_the_whole_name(self, lines):
        assert find_names(["Jennifer Connelly"], lines) == ()


class TestDubbing:
    """Repérage des crédits de doublage placés après le vrai générique."""

    @pytest.mark.parametrize(
        "line",
        [
            "Deutsche Fassung",
            "Version française",
            "Versiôn en castellano",
            "Version en espanol",
            "Versione Italiana",
            "Versäo Brasileira",
            "Türkçe Versiyonu",
        ],
    )
    def test_recognises_dubbing_cards(self, line):
        assert dubbing_start({10: [line], 20: ["Key Grip"]}) == 10

    @pytest.mark.parametrize("line", ["Dubbing Mixer", "Voice Casting", "Version 2"])
    def test_ordinary_credits_are_not_dubbing(self, line):
        assert dubbing_start({10: [line]}) is None

    def test_goes_back_over_unreadable_cards(self):
        """Les cartons japonais, illisibles, ne coupent pas la remontée."""
        frames = {
            **{4: ["Türkçe Versiyonu"], 28: ["AAS a he"], 34: []},
            **{46: ["Versione Italiana"], 100: ["Key Grip"], 94: []},
            **{64: ["Version française"], 160: ["JOE LEONARD"]},
        }
        assert dubbing_start(frames) == 64

    def test_dubbing_mentioned_far_from_the_end_is_ignored(self):
        assert dubbing_start({5: ["Key Grip"], 200: ["Version française"]}) is None

    @pytest.mark.asyncio
    async def test_reads_the_real_end_before_dubbing(self, monkeypatch):
        """Une fois le doublage repéré, la zone lue précède son premier carton."""
        reader, times = CreditsReader(), []

        async def duration(*command, **kwargs):
            return b"3300"

        async def frame(path, time, lines, title_card=False):
            times.append(time)
            return ["Version française"] if time >= 3200 else ["Key Grip"]

        monkeypatch.setattr(ca, "_run", duration)
        monkeypatch.setattr(reader, "_read_frame", frame)
        path = Path("f.mkv")
        await reader.read(path, "last_minute", [])
        await reader.read(path, "end", [])
        times.clear()
        await reader.read(path, "before_dubbing", [])
        assert times and 3190 < max(times) < 3205
        assert min(times) > 3100

        times.clear()
        await reader.read(Path("autre.mkv"), "before_dubbing", [])
        assert times == []


class TestOpening:
    """Sonde du début : le générique n'est lu finement que là où il se trouve."""

    @staticmethod
    async def _times(monkeypatch, card, start, stop, duration=b"3300"):
        """Instants sondés, puis séquences lues, si ``card`` est à l'écran."""
        reader, times, sequences = CreditsReader(), [], []

        async def run(*command, **kwargs):
            return duration

        async def frame(path, time, lines, title_card=False):
            assert title_card
            times.append(time)
            return [card] if start <= time <= stop else ["ie Se"]

        async def sequence(path, first, length, lines):
            sequences.append((first, length))

        monkeypatch.setattr(ca, "_run", run)
        monkeypatch.setattr(reader, "_read_frame", frame)
        monkeypatch.setattr(reader, "_read_sequence", sequence)
        await reader.read(Path("f.mkv"), "opening", [])
        return times, [s for first, n in sequences for s in range(first, first + n)]

    @pytest.mark.asyncio
    async def test_opening_credits_are_read_every_second(self, monkeypatch):
        """Cas réel : prologue de six minutes, vedettes avant les producteurs."""
        _, read = await self._times(monkeypatch, "EXECUTIVE PRODUCER", 400, 430)
        assert set(range(360, 430)) <= set(read)
        assert len(read) == len(set(read))

    @pytest.mark.asyncio
    async def test_no_opening_credits_costs_only_the_probe(self, monkeypatch):
        times, read = await self._times(monkeypatch, "", 0, 0)
        assert 0 < len(times) <= 90
        assert read == []

    @pytest.mark.asyncio
    async def test_short_video_does_not_reread_the_end(self, monkeypatch):
        times, read = await self._times(monkeypatch, "Directed by", 0, 900, b"900")
        assert max(times) < 600
        assert read and max(read) < 600

    @pytest.mark.asyncio
    async def test_every_image_of_a_sequence_is_read(self, monkeypatch):
        """ffmpeg rend les images d'une séquence bout à bout, en une seule fois."""
        images = [ca._PNG + b"JENNIFER\nCONNELLY", ca._PNG + b"JOEL EDGERTON"]

        async def run(*command, stdin=None):
            return stdin.removeprefix(ca._PNG) if stdin else b"".join(images)

        monkeypatch.setattr(ca, "_run", run)
        lines = []
        await CreditsReader()._read_sequence(Path("f.mkv"), 10, 2, lines)
        texts = sorted(line for line in lines if line != ca.FRAME_BREAK)
        assert texts == ["CONNELLY", "JENNIFER", "JOEL EDGERTON"]
        assert lines.count(ca.FRAME_BREAK) == 2


class FakeReader:
    """Lecteur simulé : texte par (nom de fichier, zone)."""

    def __init__(self, texts):
        self.texts = texts
        self.calls = []

    async def read(self, path, zone, lines):
        self.calls.append((path.name, zone))
        lines.extend(self.texts.get((path.name, zone), []))


CASTS = {"a": tuple(A), "b": tuple(B)}
RESULTS = [
    SearchResult(id="a", title="The Killing", year=2011, score=100, source="tvdb"),
    SearchResult(id="b", title="The Killing", year=2007, score=100, source="tvdb"),
]


async def _names(source, media_id):
    return CASTS[media_id]


class TestVerify:
    """Enchaînement des zones et des épisodes."""

    @pytest.mark.asyncio
    async def test_end_not_read_when_opening_is_enough(self, tmp_path):
        reader = FakeReader({("f.mkv", "opening"): A})
        verdict = await verify_by_credits(
            tmp_path / "f.mkv", RESULTS, _names, reader=reader
        )
        assert verdict.recommended.candidate.result.id == "a"
        assert reader.calls == [("f.mkv", "last_minute"), ("f.mkv", "opening")]

    @pytest.mark.asyncio
    async def test_end_completes_opening(self, tmp_path):
        reader = FakeReader({("f.mkv", "opening"): A[:1], ("f.mkv", "end"): A[1:2]})
        verdict = await verify_by_credits(
            tmp_path / "f.mkv", RESULTS, _names, reader=reader
        )
        assert verdict.recommended is not None

    @pytest.mark.asyncio
    async def test_series_cumulates_siblings(self, tmp_path):
        for n in (1, 2, 3, 4):
            (tmp_path / f"The.Killing.S01E0{n}.mkv").write_bytes(b"x")
        reader = FakeReader(
            {
                ("The.Killing.S01E01.mkv", "end"): A[:1],
                ("The.Killing.S01E02.mkv", "end"): A[1:2],
            }
        )
        path = tmp_path / "The.Killing.S01E01.mkv"
        verdict = await verify_by_credits(
            path, RESULTS, _names, is_series=True, reader=reader
        )
        assert verdict.recommended is not None
        assert verdict.files_read == 2
        assert "The.Killing.S01E03.mkv" not in {c[0] for c in reader.calls}

    @pytest.mark.asyncio
    async def test_tribute_to_original_cast_does_not_win(self, tmp_path):
        """
        Régression King Kong (2005) : ses dernières minutes saluent les acteurs
        de 1933, son propre casting défile plus tôt.
        """

        async def names(source, media_id):
            return tuple(KONG_1933 if media_id == "a" else KONG_2005)

        reader = FakeReader(
            {("f.mkv", "end"): KONG_1933[:3], ("f.mkv", "before_end"): KONG_2005}
        )
        verdict = await verify_by_credits(
            tmp_path / "f.mkv", RESULTS, names, reader=reader
        )
        assert verdict.recommended.candidate.result.id == "b"

    @pytest.mark.asyncio
    async def test_weak_evidence_needs_a_complete_reading(self, tmp_path):
        """Peu de noms et lecture interrompue : pas de conclusion."""

        async def names(source, media_id):
            return tuple(KONG_2005) if media_id == "a" else tuple(B)

        class Slow(FakeReader):
            async def read(self, path, zone, lines):
                await super().read(path, zone, lines)
                if zone not in ("last_minute", "opening"):
                    await asyncio.sleep(10)

        verdict = await verify_by_credits(
            tmp_path / "f.mkv",
            RESULTS,
            names,
            reader=Slow({("f.mkv", "opening"): KONG_2005[:3]}),
            timeout=0.1,
        )
        assert verdict.recommended is None
        assert "interrompue" in verdict.reason

    @pytest.mark.asyncio
    async def test_slow_opening_leaves_time_for_the_end(self, tmp_path):
        """Audit M3 : un début trop long à lire n'empêche pas de lire la fin."""

        class SlowOpening(FakeReader):
            async def read(self, path, zone, lines):
                if zone == "opening":
                    await asyncio.sleep(10)
                await super().read(path, zone, lines)

        reader = SlowOpening({("f.mkv", "end"): A})
        verdict = await verify_by_credits(
            tmp_path / "f.mkv", RESULTS, _names, reader=reader, timeout=0.5
        )
        assert verdict.recommended.candidate.result.id == "a"

    @pytest.mark.asyncio
    async def test_unavailable_cast_is_reported(self, tmp_path):
        async def names(source, media_id):
            if media_id == "b":
                raise RuntimeError("API en panne")
            return CASTS[media_id]

        reader = FakeReader({("f.mkv", "end"): A})
        results = [RESULTS[0], replace(RESULTS[1], score=60)]
        verdict = await verify_by_credits(
            tmp_path / "f.mkv", results, names, reader=reader
        )
        assert verdict.recommended.candidate.result.id == "a"
        assert [c.result.id for c in verdict.without_cast] == ["b"]

    @pytest.mark.asyncio
    async def test_series_without_any_cast_reads_nothing(self, tmp_path):
        async def names(source, media_id):
            return ()

        reader = FakeReader({})
        verdict = await verify_by_credits(
            tmp_path / "f.mkv", RESULTS, names, reader=reader, is_series=True
        )
        assert verdict.recommended is None
        assert reader.calls == []

    @pytest.mark.asyncio
    async def test_compares_ten_best_scores(self, tmp_path):
        asked = []

        async def names(source, media_id):
            asked.append(media_id)
            return tuple(A)

        results = [SearchResult(id=str(i), title="T", score=i) for i in range(15)]
        await verify_by_credits(
            tmp_path / "f.mkv", results, names, reader=FakeReader({})
        )
        assert sorted(map(int, asked)) == list(range(5, 15))


class TestCopyrightYears:
    """Années lues près d'une mention de copyright."""

    def test_lines_of_two_images_are_not_joined(self):
        lines = ["© Warner", ca.FRAME_BREAK, "1999"]
        assert copyright_years(lines) == []
        assert find_names(["Mireille Enos"], ["Mireille", ca.FRAME_BREAK, "Enos"]) == ()

    @pytest.mark.parametrize(
        ("lines", "years"),
        [
            (["© 1978 Warner Bros."], [1978]),
            (["Copyright ©", "", "2015 Studio"], [2015]),
            (["(C) MCMLXXVIII Film Export"], [1978]),
            (["COPYRIGHT MMXXI"], [2021]),
            (["Tourné en 1978"], []),
            (["© 19781 rue du Bac"], []),
            (["© 2978"], []),
        ],
    )
    def test_reads_years(self, lines, years):
        assert copyright_years(lines) == years


SUPERMAN = Path("/dl/Superman.MULTi.2160p.mkv")
FILMS = [
    SearchResult(id="new", title="Superman", year=2025, score=100, source="tmdb"),
    SearchResult(id="old", title="Superman", year=1978, score=67, source="tmdb"),
]


async def _verify_film(texts, films=FILMS, path=SUPERMAN, casts=None, **kwargs):
    """Vérifie un film dont les zones contiennent les textes donnés."""

    async def names(source, media_id):
        return tuple((casts or {}).get(media_id, ()))

    reader = FakeReader({(path.name, zone): text for zone, text in texts.items()})
    verdict = await verify_by_credits(path, films, names, reader=reader, **kwargs)
    return verdict, [zone for _, zone in reader.calls]


class TestVerifyByYear:
    """L'année du copyright conclut avant le casting, films seulement."""

    @pytest.mark.asyncio
    async def test_year_alone_concludes_in_last_minute(self):
        """Régression Superman : le fichier dit 1978, même mieux noté en 2025."""
        verdict, zones = await _verify_film({"last_minute": ["© 1978 Warner"]})
        assert verdict.recommended.candidate.result.id == "old"
        assert (verdict.by_year, verdict.year) == (True, 1978)
        assert zones == ["last_minute"]

    @pytest.mark.asyncio
    async def test_latest_year_wins_over_archives(self):
        verdict, _ = await _verify_film(
            {"last_minute": ["© 1978 chanson", "© 2024 Studio"]}
        )
        assert verdict.recommended.candidate.result.id == "new"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("films", "path"),
        [
            (FILMS[1:], SUPERMAN),  # candidat unique : rien à départager
            ([*FILMS, replace(FILMS[0], id="x", year=None)], SUPERMAN),
            ([*FILMS, replace(FILMS[0], id="x", year=1979)], SUPERMAN),
            (FILMS, Path("/dl/Autre.Histoire.mkv")),  # titre différent
        ],
    )
    async def test_year_is_not_enough(self, films, path):
        verdict, _ = await _verify_film(
            {"last_minute": ["© 1978 Warner"]}, films=films, path=path
        )
        assert verdict.recommended is None

    @pytest.mark.asyncio
    async def test_cast_takes_over_without_year(self):
        verdict, _ = await _verify_film({"end": A}, casts={"old": A, "new": B})
        assert verdict.recommended.candidate.result.id == "old"
        assert not verdict.by_year

    @pytest.mark.asyncio
    async def test_year_and_cast_disagreement_blocks(self):
        verdict, _ = await _verify_film(
            {"last_minute": ["© 2025 Studio", *A]}, casts={"old": A, "new": B}
        )
        assert verdict.recommended is None
        assert "contredisent" in verdict.reason

    @pytest.mark.asyncio
    async def test_recent_copyright_needs_the_cast_when_an_older_rival_has_one(self):
        """Audit M2 : réédition 2025 du film de 1978, sans mention de restauration."""
        verdict, zones = await _verify_film(
            {"last_minute": ["© 2025 Studio"], "end": A}, casts={"old": A, "new": B}
        )
        assert "end" in zones
        assert verdict.recommended is None
        assert "contredisent" in verdict.reason

    @pytest.mark.asyncio
    async def test_oldest_candidate_year_still_concludes_at_once(self):
        verdict, zones = await _verify_film(
            {"last_minute": ["© 1978 Warner"]}, casts={"old": A, "new": B}
        )
        assert verdict.recommended.candidate.result.id == "old"
        assert zones == ["last_minute"]

    @pytest.mark.asyncio
    async def test_series_ignore_the_year(self):
        """Le copyright d'un épisode n'est pas l'année de la série."""
        verdict, _ = await _verify_film(
            {"last_minute": ["© 1978 Warner"]},
            casts={"old": A, "new": B},
            is_series=True,
            path=Path("/absent/Superman.mkv"),
        )
        assert verdict.recommended is None


class TestSiblings:
    """Épisodes voisins utilisables pour le cumul."""

    def test_same_folder_season_title_and_year_only(self, tmp_path):
        names = [
            "The.Killing.2011.S01E01.mkv",
            "The.Killing.2011.S01E02.mkv",
            "The.Killing.2011.S01E03.srt",
            "The.Killing.2011.S02E01.mkv",
            "The.Killing.2007.S01E04.mkv",
            "Borgen.S01E05.mkv",
        ]
        for n in names:
            (tmp_path / n).write_bytes(b"x")
        found = sibling_episodes(tmp_path / names[0])
        assert [p.name for p in found] == ["The.Killing.2011.S01E02.mkv"]

    def test_at_most_two(self, tmp_path):
        for n in range(1, 7):
            (tmp_path / f"Show.S01E0{n}.mkv").write_bytes(b"x")
        assert len(sibling_episodes(tmp_path / "Show.S01E01.mkv")) == 2

    def test_movie_has_no_sibling(self, tmp_path):
        (tmp_path / "Autre.S01E01.mkv").write_bytes(b"x")
        assert sibling_episodes(tmp_path / "Film.2011.mkv") == []


def _fake_bin(folder: Path, name: str, body: str) -> None:
    script = folder / name
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)


class TestProcesses:
    """Outils externes : présence, échéance, nettoyage."""

    def test_missing_tesseract_explains_what_to_do(self, monkeypatch):
        monkeypatch.setattr(
            ca.shutil, "which", lambda n: None if n == "tesseract" else f"/bin/{n}"
        )
        assert "apt install tesseract-ocr" in missing_prerequisites()

    def test_missing_language_explains_what_to_do(self, tmp_path, monkeypatch):
        _fake_bin(tmp_path, "tesseract", "echo eng")
        for name in ("ffmpeg", "ffprobe"):
            _fake_bin(tmp_path, name, "true")
        monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
        assert "tesseract-ocr-fra" in missing_prerequisites()

    @pytest.mark.asyncio
    async def test_timeout_keeps_text_and_leaves_no_process(
        self, tmp_path, monkeypatch
    ):
        """À l'échéance : lignes déjà lues gardées, processus tués."""
        pids = tmp_path / "pids"
        _fake_bin(tmp_path, "ffprobe", "echo 3000")
        _fake_bin(tmp_path, "ffmpeg", "echo image")
        _fake_bin(
            tmp_path,
            "tesseract",
            f"if mkdir {tmp_path}/premier 2>/dev/null; then echo 'Mireille Enos'; "
            f"else echo $$ >> {pids}; exec sleep 60; fi",
        )
        monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")

        reader = CreditsReader()
        verdict = await asyncio.wait_for(
            verify_by_credits(
                tmp_path / "f.mkv", RESULTS, _names, reader=reader, timeout=1.5
            ),
            timeout=10,
        )

        assert verdict.recommended is None
        assert verdict.evidences[0].found == (A[0],)
        started = pids.read_text().split()
        assert started
        for pid in started:
            assert not Path(f"/proc/{pid}").exists()


@pytest.mark.parametrize("error", [OSError("absent"), TimeoutExpired("tesseract", 10)])
def test_tesseract_en_panne_est_signale(monkeypatch, error):
    """Audit M7 : pas d'erreur 500 à l'affichage d'un fichier."""

    def _fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(ca.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(ca.subprocess, "run", _fail)
    assert "ne répond pas" in ca.missing_prerequisites()
