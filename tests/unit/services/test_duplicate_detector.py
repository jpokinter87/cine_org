"""
Tests unitaires pour DuplicateDetector.

Vérifie :
- Détection de doublons par titre normalisé (films et séries)
- Cas Gomorra : titre sans année vs titre avec année
- Pas de faux positifs sur titres différents
- Comparaison de qualité avec recommandation
"""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.services.duplicate_detector import (
    DuplicateDetector,
    DuplicateMatch,
)


@pytest.fixture
def video_dir(tmp_path: Path) -> Path:
    """Crée une structure video/ de test."""
    video = tmp_path / "video"
    video.mkdir()
    return video


@pytest.fixture
def detector() -> DuplicateDetector:
    return DuplicateDetector()


class TestDetectDuplicateFilms:
    """Détection de doublons pour les films."""

    def test_detect_exact_title_different_year(
        self, detector: DuplicateDetector, video_dir: Path
    ):
        """Gomorra (sans année) existe, on transfère Gomorra (2014)."""
        # Créer un dossier existant sans année
        films_dir = video_dir / "Films" / "Drame" / "G-H" / "Gomorra"
        films_dir.mkdir(parents=True)
        # Créer un fichier vidéo existant
        (films_dir / "Gomorra.mkv").write_bytes(b"\x00" * 1024)

        result = detector.detect_duplicate(
            title="Gomorra",
            year=2014,
            video_dir=video_dir,
            is_series=False,
        )

        assert result is not None
        assert result.existing_title == "Gomorra"
        assert "Gomorra" in str(result.existing_dir)

    def test_detect_exact_title_same_name(
        self, detector: DuplicateDetector, video_dir: Path
    ):
        """Matrix (1999) existe, on transfère Matrix (1999) — même titre avec fichiers."""
        films_dir = video_dir / "Films" / "Action" / "M-N" / "Matrix (1999)"
        films_dir.mkdir(parents=True)
        (films_dir / "Matrix (1999) Multi H265 1080p.mkv").write_bytes(b"\x00" * 2048)

        result = detector.detect_duplicate(
            title="Matrix",
            year=1999,
            video_dir=video_dir,
            is_series=False,
        )

        assert result is not None
        assert "Matrix" in result.existing_title

    def test_no_match_different_title(
        self, detector: DuplicateDetector, video_dir: Path
    ):
        """Pas de faux positif sur des titres différents."""
        films_dir = video_dir / "Films" / "Action" / "A-B" / "Avatar (2009)"
        films_dir.mkdir(parents=True)
        (films_dir / "Avatar.mkv").write_bytes(b"\x00" * 1024)

        result = detector.detect_duplicate(
            title="Alien",
            year=1979,
            video_dir=video_dir,
            is_series=False,
        )

        assert result is None

    def test_no_match_empty_video_dir(
        self, detector: DuplicateDetector, video_dir: Path
    ):
        """Pas de match si le répertoire Films/ n'existe pas."""
        result = detector.detect_duplicate(
            title="Matrix",
            year=1999,
            video_dir=video_dir,
            is_series=False,
        )

        assert result is None

    def test_detect_with_article_difference(
        self, detector: DuplicateDetector, video_dir: Path
    ):
        """'Matrix' vs 'The Matrix' — articles ignorés."""
        films_dir = video_dir / "Films" / "Action" / "M-N" / "The Matrix (1999)"
        films_dir.mkdir(parents=True)
        (films_dir / "The Matrix.mkv").write_bytes(b"\x00" * 1024)

        result = detector.detect_duplicate(
            title="Matrix",
            year=1999,
            video_dir=video_dir,
            is_series=False,
        )

        assert result is not None


class TestDetectDuplicateSeries:
    """Détection de doublons pour les séries."""

    def test_detect_series_year_mismatch(
        self, detector: DuplicateDetector, video_dir: Path
    ):
        """Gomorra (sans année) existe en séries, on transfère Gomorra (2014)."""
        series_dir = video_dir / "Series" / "TV" / "G-H" / "Ga-Ha" / "Gomorra"
        series_dir.mkdir(parents=True)
        saison = series_dir / "Saison 01"
        saison.mkdir()
        (saison / "Gomorra S01E01.mkv").write_bytes(b"\x00" * 1024)

        result = detector.detect_duplicate(
            title="Gomorra",
            year=2014,
            video_dir=video_dir,
            is_series=True,
        )

        assert result is not None
        assert result.existing_title == "Gomorra"

    def test_detect_series_same_name_existing_episodes(
        self, detector: DuplicateDetector, video_dir: Path
    ):
        """Série existe avec le même nom et des épisodes — conflit."""
        series_dir = (
            video_dir / "Series" / "TV" / "G-H" / "Ga-Ha" / "Gomorra (2014)"
        )
        series_dir.mkdir(parents=True)
        saison = series_dir / "Saison 01"
        saison.mkdir()
        (saison / "Gomorra (2014) - S01E01.mkv").write_bytes(b"\x00" * 1024)
        (saison / "Gomorra (2014) - S01E02.mkv").write_bytes(b"\x00" * 1024)

        result = detector.detect_duplicate(
            title="Gomorra",
            year=2014,
            video_dir=video_dir,
            is_series=True,
        )

        assert result is not None
        assert len(result.existing_files) == 2

    def test_no_match_different_series(
        self, detector: DuplicateDetector, video_dir: Path
    ):
        """Pas de faux positif entre séries différentes."""
        series_dir = (
            video_dir / "Series" / "TV" / "B-C" / "Ba-Ca" / "Breaking Bad (2008)"
        )
        series_dir.mkdir(parents=True)
        saison = series_dir / "Saison 01"
        saison.mkdir()
        (saison / "Breaking Bad S01E01.mkv").write_bytes(b"\x00" * 1024)

        result = detector.detect_duplicate(
            title="Better Call Saul",
            year=2015,
            video_dir=video_dir,
            is_series=True,
        )

        assert result is None


class TestPartialSeasons:
    """Détection de saisons partielles — les nouvelles saisons ne sont pas des doublons."""

    def test_existing_seasons_collected(
        self, detector: DuplicateDetector, video_dir: Path
    ):
        """Les saisons existantes sont collectées dans le DuplicateMatch."""
        series_dir = (
            video_dir / "Series" / "TV" / "B-C" / "Bureau des Legendes (2015)"
        )
        series_dir.mkdir(parents=True)
        for s in [1, 2, 3]:
            saison = series_dir / f"Saison {s:02d}"
            saison.mkdir()
            (saison / f"BDL S{s:02d}E01.mkv").write_bytes(b"\x00" * 1024)

        result = detector.detect_duplicate(
            title="Bureau des Legendes",
            year=2015,
            video_dir=video_dir,
            is_series=True,
        )

        assert result is not None
        assert result.existing_seasons == {1, 2, 3}

    def test_metadata_extracted_from_filename(
        self, detector: DuplicateDetector, video_dir: Path
    ):
        """Résolution et codecs extraits du nom de fichier standardisé."""
        films_dir = video_dir / "Films" / "Action" / "M-N" / "Matrix (1999)"
        films_dir.mkdir(parents=True)
        (films_dir / "Matrix (1999) FR DTS x265 1080p.mkv").write_bytes(
            b"\x00" * 2048
        )

        result = detector.detect_duplicate(
            title="Matrix",
            year=1999,
            video_dir=video_dir,
            is_series=False,
        )

        assert result is not None
        assert len(result.existing_files) == 1
        f = result.existing_files[0]
        assert f.resolution == "1080p"
        assert f.video_codec == "x265"
        assert f.audio_codec == "DTS"

    def test_bitrate_in_breakdown(self, detector: DuplicateDetector):
        """Le breakdown contient le bitrate calculé et influence le score."""
        from src.services.transferer import ExistingFileInfo

        # 2 Go pour 54 min → ~5 Mb/s (score 65)
        existing_files = [
            ExistingFileInfo(
                path=Path("/fake/old.mkv"),
                size_bytes=2_000_000_000,
                resolution="1080p",
                video_codec="HEVC",
                audio_codec="AAC",
                duration_seconds=3240,
            )
        ]
        # 450 Mo pour 54 min → ~1.1 Mb/s (score 35)
        new_file = ExistingFileInfo(
            path=Path("/fake/new.mkv"),
            size_bytes=450_000_000,
            resolution="1080p",
            video_codec="HEVC",
            audio_codec="AAC",
            duration_seconds=3240,
        )

        comparison = detector.compare_quality(existing_files, new_file)
        assert comparison.existing_breakdown["video_bitrate"] != "?"
        assert comparison.new_breakdown["video_bitrate"] != "?"
        # L'ancien a un bien meilleur débit → score supérieur
        assert comparison.existing_score > comparison.new_score
        assert comparison.recommended == "old"


class TestCompareQuality:
    """Comparaison de qualité entre versions."""

    def test_new_better_quality(self, detector: DuplicateDetector):
        """Le nouveau (1080p HEVC) est meilleur que l'ancien (720p H264)."""
        from src.services.transferer import ExistingFileInfo

        existing_files = [
            ExistingFileInfo(
                path=Path("/fake/old.mkv"),
                size_bytes=700_000_000,
                resolution="720p",
                video_codec="H.264",
                audio_codec="AC3",
            )
        ]
        new_file = ExistingFileInfo(
            path=Path("/fake/new.mkv"),
            size_bytes=1_500_000_000,
            resolution="1080p",
            video_codec="HEVC",
            audio_codec="DTS",
        )

        comparison = detector.compare_quality(existing_files, new_file)

        assert comparison.recommended == "new"
        assert comparison.new_score > comparison.existing_score

    def test_old_better_quality(self, detector: DuplicateDetector):
        """L'ancien (4K HEVC) est meilleur que le nouveau (720p H264)."""
        from src.services.transferer import ExistingFileInfo

        existing_files = [
            ExistingFileInfo(
                path=Path("/fake/old.mkv"),
                size_bytes=5_000_000_000,
                resolution="4K",
                video_codec="HEVC",
                audio_codec="TrueHD",
            )
        ]
        new_file = ExistingFileInfo(
            path=Path("/fake/new.mkv"),
            size_bytes=400_000_000,
            resolution="720p",
            video_codec="H.264",
            audio_codec="AAC",
        )

        comparison = detector.compare_quality(existing_files, new_file)

        assert comparison.recommended == "old"
        assert comparison.existing_score > comparison.new_score

    def test_equal_quality_prefers_new(self, detector: DuplicateDetector):
        """À qualité égale, recommander le nouveau (plus récent)."""
        from src.services.transferer import ExistingFileInfo

        existing_files = [
            ExistingFileInfo(
                path=Path("/fake/old.mkv"),
                size_bytes=1_500_000_000,
                resolution="1080p",
                video_codec="HEVC",
                audio_codec="AC3",
            )
        ]
        new_file = ExistingFileInfo(
            path=Path("/fake/new.mkv"),
            size_bytes=1_500_000_000,
            resolution="1080p",
            video_codec="HEVC",
            audio_codec="AC3",
        )

        comparison = detector.compare_quality(existing_files, new_file)

        assert comparison.recommended == "new"


class TestMissingEpisodeNotDuplicate:
    """Un épisode manquant ajouté à une série existante n'est PAS un doublon.

    Bug critique corrigé : ajouter S01E06 à une série qui a S01E01-E05
    ne doit pas marquer l'épisode comme doublon (et donc sandbox toute la série).
    """

    def test_missing_episode_not_duplicate(
        self, detector: DuplicateDetector, video_dir: Path
    ):
        """Épisode S01E06 manquant dans une série qui a S01E01-E05."""
        series_dir = (
            video_dir
            / "Series"
            / "Animation"
            / "K-L"
            / "Love, Death & Robots (2019)"
        )
        saison = series_dir / "Saison 01"
        saison.mkdir(parents=True)
        for ep in range(1, 6):
            (saison / f"Love, Death & Robots (2019) - S01E{ep:02d}.mkv").write_bytes(
                b"\x00" * 1024
            )

        result = detector.detect_duplicate(
            title="Love, Death & Robots",
            year=2019,
            video_dir=video_dir,
            is_series=True,
        )

        assert result is not None
        assert result.existing_episodes is not None
        assert "S01E06" not in result.existing_episodes
        assert "S01E01" in result.existing_episodes

    def test_existing_episode_is_duplicate(
        self, detector: DuplicateDetector, video_dir: Path
    ):
        """Épisode S01E01 existe déjà → c'est un vrai doublon."""
        series_dir = (
            video_dir
            / "Series"
            / "Animation"
            / "K-L"
            / "Love, Death & Robots (2019)"
        )
        saison = series_dir / "Saison 01"
        saison.mkdir(parents=True)
        (saison / "Love, Death & Robots (2019) - S01E01.mkv").write_bytes(
            b"\x00" * 1024
        )

        result = detector.detect_duplicate(
            title="Love, Death & Robots",
            year=2019,
            video_dir=video_dir,
            is_series=True,
        )

        assert result is not None
        assert result.existing_episodes is not None
        assert "S01E01" in result.existing_episodes

    def test_existing_episodes_collected(
        self, detector: DuplicateDetector, video_dir: Path
    ):
        """Les identifiants SxxExx sont correctement collectés."""
        series_dir = video_dir / "Series" / "TV" / "B" / "Big Mouth (2022)"
        saison1 = series_dir / "Saison 01"
        saison1.mkdir(parents=True)
        saison2 = series_dir / "Saison 02"
        saison2.mkdir(parents=True)
        (saison1 / "Big Mouth (2022) - S01E01.mkv").write_bytes(b"\x00" * 1024)
        (saison1 / "Big Mouth (2022) - S01E02.mkv").write_bytes(b"\x00" * 1024)
        (saison2 / "Big Mouth (2022) - S02E01.mkv").write_bytes(b"\x00" * 1024)

        result = detector.detect_duplicate(
            title="Big Mouth",
            year=2022,
            video_dir=video_dir,
            is_series=True,
        )

        assert result is not None
        assert result.existing_episodes == {"S01E01", "S01E02", "S02E01"}


class TestScoreVideoFile:
    """Score qualité d'un fichier isolé (versions multiples d'un film)."""

    def test_2160p_mieux_note_que_1080p(self, tmp_path: Path):
        from src.services.duplicate_detector import score_video_file

        uhd = tmp_path / "Gladiator (2000) MULTi HEVC 2160p.mkv"
        fhd = tmp_path / "Gladiator (2000) MULTi HEVC 1080p.mkv"
        uhd.write_bytes(b"x")
        fhd.write_bytes(b"x")
        empty = DuplicateDetector._MediaInfoResult()
        with patch.object(DuplicateDetector, "_extract_mediainfo", return_value=empty):
            assert score_video_file(uhd) > score_video_file(fhd)

    def test_debit_mediainfo_pris_en_compte(self, tmp_path: Path):
        from src.services.duplicate_detector import score_video_file

        f = tmp_path / "Film (2000) MULTi HEVC 1080p.mkv"
        f.write_bytes(b"x")
        low = DuplicateDetector._MediaInfoResult(video_bitrate_kbps=1000)
        high = DuplicateDetector._MediaInfoResult(video_bitrate_kbps=12000)
        with patch.object(DuplicateDetector, "_extract_mediainfo", return_value=low):
            s_low = score_video_file(f)
        with patch.object(DuplicateDetector, "_extract_mediainfo", return_value=high):
            s_high = score_video_file(f)
        assert s_high > s_low

    def test_resolution_mediainfo_si_absente_du_nom(self, tmp_path: Path):
        """Nom brut (« 4KLight ») : la résolution vient de mediainfo."""
        from src.services.duplicate_detector import score_video_file

        uhd = tmp_path / "Apocalypse.Now.1979.REDUX.4KLight.HDR.x265.mkv"
        fhd = tmp_path / "apocalypse now 1979 multi 1080p hdrip x265.mkv"
        uhd.write_bytes(b"x")
        fhd.write_bytes(b"x")
        by_name = {
            uhd.name: DuplicateDetector._MediaInfoResult(resolution="3840x1636"),
            fhd.name: DuplicateDetector._MediaInfoResult(resolution="1920x816"),
        }
        with patch.object(
            DuplicateDetector,
            "_extract_mediainfo",
            side_effect=lambda p: by_name[Path(p).name],
        ):
            assert score_video_file(uhd) > score_video_file(fhd)


def _episode(series_dir: Path, name: str) -> None:
    """Crée un épisode dans Saison XX (déduite du nom SxxExx)."""
    saison = series_dir / f"Saison {name.split('S')[-1][:2]}"
    saison.mkdir(parents=True, exist_ok=True)
    (saison / name).write_bytes(b"\x00" * 1024)


class TestHomonymes:
    """Même titre, années nettement différentes : œuvres distinctes."""

    def test_series_homonyme_ignoree(self, detector, video_dir):
        """Dark Matter (2015) n'est pas un doublon de Dark Matter (2024)."""
        root = video_dir / "Series" / "TV" / "D"
        _episode(root / "Dark Matter (2015)", "Dark Matter (2015) - S02E01.mkv")

        assert detector.detect_duplicate("Dark Matter", 2024, video_dir, True) is None

    def test_film_homonyme_ignore(self, detector, video_dir):
        """War Machine (2026) n'est pas un doublon de War Machine (2017)."""
        films = video_dir / "Films" / "SF"
        films.mkdir(parents=True)
        (films / "War Machine (2026) MULTi AV1 1080p.mkv").write_bytes(b"\x00")

        assert detector.detect_duplicate("War Machine", 2017, video_dir) is None

    def test_un_an_d_ecart_reste_a_trancher(self, detector, video_dir):
        """Un an d'écart = dates de sortie divergentes entre bases : à trancher."""
        films = video_dir / "Films" / "Drame"
        films.mkdir(parents=True)
        (films / "Phoenix (2015) MULTi 1080p.mkv").write_bytes(b"\x00")

        assert detector.detect_duplicate("Phoenix", 2014, video_dir) is not None

    def test_homonyme_ne_masque_pas_le_vrai_doublon(self, detector, video_dir):
        """Le vrai doublon est trouvé même si l'homonyme est lu avant ou après."""
        root = video_dir / "Series" / "TV" / "D"
        for year in (2015, 2024, 1998):
            _episode(
                root / f"Dark Matter ({year})", f"Dark Matter ({year}) - S02E01.mkv"
            )

        result = detector.detect_duplicate("Dark Matter", 2024, video_dir, True)

        assert result is not None
        assert result.existing_dir.name == "Dark Matter (2024)"


class TestEpisodesSurPlusieursDossiers:
    """Une série répartie entre « Titre » et « Titre (Année) »."""

    @pytest.mark.parametrize("episode", ["S01E01", "S01E13"])
    def test_chaque_episode_compare_a_son_dossier(self, video_dir, episode):
        """Defiance : S01E01 est dans le dossier sans année, S01E13 dans l'autre."""
        from src.adapters.cli.batch_builder import _detect_duplicates

        root = video_dir / "Series" / "TV" / "D"
        _episode(root / "Defiance", "Defiance - S01E01.mkv")
        _episode(root / "Defiance (2013)", "Defiance (2013) - S01E13.mkv")
        expected = {"S01E01": "Defiance", "S01E13": "Defiance (2013)"}

        [t] = _detect_duplicates(
            [
                {
                    "title": "Defiance",
                    "year": 2013,
                    "is_series": True,
                    "new_filename": f"Defiance (2013) - {episode} - x.mkv",
                }
            ],
            video_dir,
        )

        assert t["has_duplicate"] is True
        assert t["duplicate_match"].existing_dir.name == expected[episode]

    def test_episode_absent_partout_n_est_pas_un_doublon(self, video_dir):
        """Un épisode présent dans aucun des dossiers reste prêt à ranger."""
        from src.adapters.cli.batch_builder import _detect_duplicates

        root = video_dir / "Series" / "TV" / "D"
        _episode(root / "Defiance", "Defiance - S01E01.mkv")
        _episode(root / "Defiance (2013)", "Defiance (2013) - S01E13.mkv")

        [t] = _detect_duplicates(
            [
                {
                    "title": "Defiance",
                    "year": 2013,
                    "is_series": True,
                    "new_filename": "Defiance (2013) - S02E01 - x.mkv",
                }
            ],
            video_dir,
        )

        assert t["has_duplicate"] is False
