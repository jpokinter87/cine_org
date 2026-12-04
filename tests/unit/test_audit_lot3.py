"""Tests de non-régression pour le Lot 3 de l'audit croisé (parsing, renamer, organizer, APIs, Jellyfin, maintenance)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from src.adapters.api.retry import RateLimitError, request_with_retry
from src.adapters.api.tvdb_client import TVDBClient
from src.adapters.parsing.guessit_parser import GuessitFilenameParser
from src.adapters.parsing.mediainfo_extractor import MediaInfoExtractor
from src.core.entities.media import Episode, Series
from src.core.value_objects.media_info import Resolution
from src.infrastructure.persistence.models import MovieModel
from src.services.cleanup.dataclasses import CleanupReport, CrossGenreDuplicate
from src.services.cleanup.report_cache import load_report_cache, save_report_cache
from src.services.completeness.completeness_checker import CompletenessChecker
from src.services.duplicate_detector import DuplicateDetector
from src.services.jellyfin.nfo_builder import build_movie_nfo
from src.services.organizer import (
    _map_genre_to_folder,
    _navigate_to_leaf,
    get_priority_genre,
    get_series_type,
)
from src.services.quality_scorer import score_resolution
from src.services.renamer import generate_series_filename
from src.services.repair.repair_service import RepairService
from src.utils.helpers import strip_article


class TestParsingRenamerOrganizer:
    def test_mediainfo_codecs_iso639_and_string_channels(self):
        ext = MediaInfoExtractor()
        assert ext._normalize_audio_codec("E-AC-3") == "E-AC3"
        assert ext._normalize_audio_codec("DTS-HD MA") == "DTS-HD"
        assert ext._format_channels("6") == "5.1"
        assert ext._format_channels("Object Based / 8") == "7.1"

        tracks = [
            SimpleNamespace(language="ger"),
            SimpleNamespace(language="jpn"),
            SimpleNamespace(language="spa"),
            SimpleNamespace(language="und"),
        ]
        langs = ext._extract_audio_languages(tracks)
        assert [lang.code for lang in langs] == ["de", "ja", "es"]

    def test_guessit_unwraps_list_audio_codecs(self):
        parsed = GuessitFilenameParser().parse("Film.2020.1080p.TrueHD.AC3.mkv")
        assert parsed.audio_codec is not None
        assert not parsed.audio_codec.startswith("[")

    def test_renamer_respects_255_utf8_bytes_and_series_part(self):
        series = Series(title="É" * 160, year=2024)
        ep = Episode(season_number=1, episode_number=1, title="À" * 160)
        name = generate_series_filename(series, ep, None, ".mkv", part=2)
        assert len(name.encode("utf-8")) <= 255
        assert "Partie 2" in name

    def test_organizer_french_accents_familial_documentary_and_cycles(
        self, tmp_path: Path
    ):
        assert get_priority_genre(("Romance", "Comédie")) == "Comedie"
        assert _map_genre_to_folder(get_priority_genre(("Familial",))) == "Films pour enfants"
        assert get_series_type(("Documentary",)) == "Series documentaires"
        assert strip_article("L\u2019Odyssée") == "Odyssée"

        # Cycle de symlinks : ne doit pas boucler infiniment
        a = tmp_path / "A"
        a.mkdir()
        (a / "A").symlink_to(a)
        assert _navigate_to_leaf(tmp_path, "Avatar") == a

    def test_duplicate_detector_finds_flat_movie_and_cinemascope_score(
        self, tmp_path: Path
    ):
        video_dir = tmp_path / "video"
        genre_dir = video_dir / "Films" / "Action" / "M"
        genre_dir.mkdir(parents=True)
        (genre_dir / "Matrix (1999) MULTi HEVC 1080p.mkv").write_bytes(b"x")

        det = DuplicateDetector()
        match = det.detect_duplicate("Matrix", 1999, video_dir, is_series=False)
        assert match is not None
        assert match.existing_title == "Matrix"
        # Cinémascope 1080p (1920x800) doit scorer 75 comme 1080p
        assert score_resolution(Resolution(width=1920, height=800)) == 75
        assert score_resolution(Resolution(width=3840, height=1600)) == 100


class TestApisJellyfinCompletenessAndMaintenance:
    @pytest.mark.asyncio
    async def test_tvdb_season_names_handles_comma_string(self):
        cache = MagicMock()
        cache.get = AsyncMock(return_value=None)
        cache.get_details = AsyncMock(return_value=None)
        cache.set_details = AsyncMock()
        client = TVDBClient(api_key="test", cache=cache)

        async def _fake_get_json(url, params=None):
            if url == "/series/1/extended":
                return {
                    "seasons": [
                        {
                            "id": 10,
                            "number": 1,
                            "name": "Saison 1",
                            "type": {"type": "official"},
                            "nameTranslations": "eng,jpn",
                        }
                    ]
                }
            if url == "/seasons/10/translations/eng":
                return {"name": "Arc One"}
            return None

        client._get_json = _fake_get_json  # type: ignore[method-assign]
        names = await client.get_season_names("1")
        assert names == {1: ("Saison 1", "Arc One")}

    @pytest.mark.asyncio
    async def test_retry_after_http_date_does_not_raise_value_error(self):
        req = httpx.Request("GET", "https://example.test")
        resp = httpx.Response(
            429,
            headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"},
            request=req,
        )
        fake_client = MagicMock()
        fake_client.request = AsyncMock(return_value=resp)

        with pytest.raises(RateLimitError) as exc_info:
            await request_with_retry(fake_client, "GET", "https://example.test", max_attempts=1)
        assert exc_info.value.retry_after == 0

    def test_nfo_builder_strips_illegal_xml_control_chars(self):
        movie = MovieModel(title="Test", overview="Texte\x0bavec\x00contrôle")
        xml_str = build_movie_nfo(movie)
        root = ET.fromstring(xml_str)
        assert root.findtext("plot") == "Texteaveccontrôle"

    @pytest.mark.asyncio
    async def test_completeness_zero_tvdb_episodes_is_unverifiable(self):
        tvdb = MagicMock()
        tvdb.get_all_episodes = AsyncMock(return_value=[])
        checker = CompletenessChecker(tvdb)
        res = await checker.compute("99999", set(), today=date(2026, 12, 4))
        assert res.status == "unverifiable"

    def test_repair_service_finds_filename_with_brackets(self, tmp_path: Path):
        storage = tmp_path / "storage"
        video = tmp_path / "video"
        storage.mkdir()
        video.mkdir()
        target = storage / "Films" / "Movie [1080p] [MULTi].mkv"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"data")

        svc = RepairService(
            file_system=MagicMock(),
            video_file_repo=MagicMock(),
            storage_dir=storage,
            video_dir=video,
        )
        found = svc._search_file_in_storage("Movie [1080p] [MULTi].mkv", "Films")
        assert found == target

    def test_report_cache_roundtrips_cross_genre_duplicates(self, tmp_path: Path):
        video_dir = tmp_path / "video"
        cg = CrossGenreDuplicate(
            target_path=Path("/storage/f.mkv"),
            keep=video_dir / "Films" / "SF" / "f.mkv",
            keep_genre="SF",
            remove=[video_dir / "Films" / "Drame" / "f.mkv"],
            remove_genres=["Drame"],
        )
        report = CleanupReport(
            video_dir=video_dir,
            broken_symlinks=[],
            misplaced_symlinks=[],
            oversized_dirs=[],
            empty_dirs=[],
            cross_genre_duplicates=[cg],
        )
        save_report_cache(report, cache_dir=tmp_path)
        loaded = load_report_cache(video_dir, cache_dir=tmp_path)
        assert loaded is not None
        assert len(loaded.cross_genre_duplicates) == 1
        assert loaded.cross_genre_duplicates[0].keep_genre == "SF"
