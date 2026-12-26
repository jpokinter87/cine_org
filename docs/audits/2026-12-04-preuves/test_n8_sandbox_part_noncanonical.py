"""N8 (round 3) — Sandbox : partie 2 d'un film au nom non canonique (sans « (Année) »).

Le correctif m2 (53be847) ne cherche plus le marqueur de partie qu'après « (Année) »
et retire le repli guessit (`part`/`cd`). Un fichier « Kill.Bill.2003.CD2.avi »
(année sans parenthèses : nom de release, encore fréquent dans le storage)
est alors lu comme partie 1 : la partie 1 vivante est prise pour son remplaçant,
le statut passe de MISSING (seule copie, purge bloquée) à REPLACED (purgeable).
Un échec = la seule copie d'une partie de film est déclarée remplacée.
"""
from pathlib import Path

import pytest
from sqlmodel import Session, SQLModel, create_engine

from src.infrastructure.persistence.models import MovieModel
from src.services.sandbox_audit import REPLACED, SandboxAuditor


@pytest.mark.parametrize(
    "sandboxed",
    ["Kill.Bill.2003.CD2.avi", "Kill.Bill.2003.Part.2.1080p.mkv"],
)
def test_part2_noncanonical_not_replaced_by_part1(tmp_path: Path, sandboxed: str):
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
        print(sandboxed, "→", audit.status, audit.replacement_path)
        assert audit.status != REPLACED
