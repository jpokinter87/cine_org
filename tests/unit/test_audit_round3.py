"""Tests de non-régression pour les constats du round 3 (M5, m4, m5)."""

from pathlib import Path

import pytest
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence.models import MovieModel
from src.services.sandbox_audit import MISSING, REPLACED, SandboxAuditor


class TestM5SandboxNonCanonicalPart:
    """M5 : les noms non canoniques (sans `(Année)`) gardent la détection de partie."""

    @pytest.mark.parametrize(
        "sandboxed",
        [
            "Kill.Bill.2003.CD2.avi",
            "Kill.Bill.2003.Part.2.1080p.mkv",
            "Kill.Bill.2003.Disc.2.mkv",
        ],
    )
    def test_noncanonical_part2_stays_missing_when_only_part1_lives(
        self, tmp_path: Path, sandboxed: str
    ):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)
        storage, sandbox = tmp_path / "storage", tmp_path / ".sandbox"
        storage.mkdir()
        sandbox.mkdir()
        live = storage / "Kill Bill (2003) FR 1080p.mkv"
        live.write_bytes(b"live")

        with Session(engine) as session:
            session.add(MovieModel(title="Kill Bill", year=2003, file_path=str(live)))
            session.commit()
            auditor = SandboxAuditor(session, sandbox).prime()
            sb = sandbox / sandboxed
            sb.write_bytes(b"old")
            audit = auditor.audit(sb)
            assert audit.status == MISSING
            assert audit.replacement_path is None

    def test_canonical_title_with_part2_before_year_still_replaced(
        self, tmp_path: Path
    ):
        engine = create_engine("sqlite:///:memory:")
        SQLModel.metadata.create_all(engine)
        storage, sandbox = tmp_path / "storage", tmp_path / ".sandbox"
        storage.mkdir()
        sandbox.mkdir()
        live = storage / "Hunger Games - La Révolte, partie 2 (2015) MULTi 1080p.mkv"
        live.write_bytes(b"live")

        with Session(engine) as session:
            session.add(
                MovieModel(
                    title="Hunger Games - La Révolte, partie 2",
                    year=2015,
                    file_path=str(live),
                )
            )
            session.commit()
            auditor = SandboxAuditor(session, sandbox).prime()
            sb = sandbox / "Hunger Games - La Révolte, partie 2 (2015) FR 720p.mkv"
            sb.write_bytes(b"old")
            audit = auditor.audit(sb)
            assert audit.status == REPLACED
            assert audit.replacement_path == live
