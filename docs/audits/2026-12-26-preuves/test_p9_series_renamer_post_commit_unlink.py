"""P9 — M15 (régression de M9 / 190cf8d) : erreur post-commit dans SeriesRenamer.

Dans `src/services/series_renamer.py:451-465`, `current_symlink.unlink()` (l.457)
s'exécute DANS le même bloc `try` APRÈS `self._session.commit()` (l.451).
Si `unlink()` lève `OSError`, `session.rollback()` est sans effet (le commit est
déjà validé en base), mais `_undo_move()` (l.465) remet le fichier sur disque à
son ancien chemin et supprime le nouveau symlink.
Résultat : la base pointe vers un fichier/symlink inexistants tandis que le vrai
fichier est revenu à l'ancien emplacement.
Un échec = désynchronisation DB ↔ disque après une erreur d'unlink post-commit.
"""

from pathlib import Path
from unittest.mock import MagicMock, patch

from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence.models import EpisodeModel, SeriesModel
from src.services.series_renamer import SeriesRenamer


def test_post_commit_unlink_error_does_not_desync_db_and_disk(tmp_path: Path):
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)

    storage = tmp_path / "storage" / "Series" / "Show (2020)" / "Saison 01"
    video = tmp_path / "video" / "Series" / "Show (2020)" / "Saison 01"
    storage.mkdir(parents=True)
    video.mkdir(parents=True)

    old_file = storage / "AncienNom - S01E01.mkv"
    old_file.write_bytes(b"video")
    old_link = video / "AncienNom - S01E01.mkv"
    old_link.symlink_to(old_file)

    with Session(engine) as session:
        series = SeriesModel(title="Show", year=2020, tvdb_id=12345)
        session.add(series)
        session.flush()
        ep = EpisodeModel(
            series_id=series.id,
            season_number=1,
            episode_number=1,
            title="Pilot",
            file_path=str(old_file),
            symlink_path=str(old_link),
        )
        session.add(ep)
        session.commit()

        extractor = MagicMock()
        extractor.extract.return_value = None
        renamer = SeriesRenamer(session=session, media_info_extractor=extractor)

        real_unlink = Path.unlink

        def _fail_old_link_unlink(self, *args, **kwargs):
            if self == old_link:
                raise PermissionError("NAS unlink refusé")
            return real_unlink(self, *args, **kwargs)

        with patch.object(Path, "unlink", _fail_old_link_unlink):
            outcomes = renamer.rename_series(series.id, dry_run=False)

        session.refresh(ep)
        db_file = Path(ep.file_path)
        db_link = Path(ep.symlink_path)
        print(
            f"status={outcomes[0].status!r} | db_file.exists={db_file.exists()} | "
            f"db_link.exists={db_link.exists()} | old_file.exists={old_file.exists()}"
        )
        assert db_file.exists(), (
            f"base désynchronisée : DB pointe vers {db_file} (absent), "
            f"alors que old_file={old_file} existe={old_file.exists()}"
        )
        assert db_link.exists(), f"symlink DB {db_link} absent sur disque"
