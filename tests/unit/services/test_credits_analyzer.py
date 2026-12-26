"""Tests de la vérification des candidats par le générique."""

import asyncio
import os
import stat
from dataclasses import replace
from pathlib import Path

import pytest

from src.core.ports.api_clients import SearchResult
from src.services import credits_analyzer as ca
from src.services.credits_analyzer import (
    CreditsCandidate,
    CreditsReader,
    copyright_years,
    decide,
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
    async def test_start_not_read_when_end_is_enough(self, tmp_path):
        reader = FakeReader({("f.mkv", "end"): A})
        verdict = await verify_by_credits(
            tmp_path / "f.mkv", RESULTS, _names, reader=reader
        )
        assert verdict.recommended.candidate.result.id == "a"
        assert reader.calls == [("f.mkv", "last_minute"), ("f.mkv", "end")]

    @pytest.mark.asyncio
    async def test_start_completes_end(self, tmp_path):
        reader = FakeReader({("f.mkv", "end"): A[:1], ("f.mkv", "start"): A[1:2]})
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
                if zone not in ("last_minute", "end"):
                    await asyncio.sleep(10)

        verdict = await verify_by_credits(
            tmp_path / "f.mkv",
            RESULTS,
            names,
            reader=Slow({("f.mkv", "end"): KONG_2005[:3]}),
            timeout=0.1,
        )
        assert verdict.recommended is None
        assert "interrompue" in verdict.reason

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
