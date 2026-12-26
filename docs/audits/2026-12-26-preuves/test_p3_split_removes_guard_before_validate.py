"""P3 — C3 : run_split retire la saison d'anomaly_groups AVANT validate_season.

Dans `src/web/season_split.py:57-76`, `group` est retiré de
`workflow.anomaly_groups` avant l'appel à `validate_season()`. Si `validate_season`
échoue à mi-parcours, `_unchecked_seasons_message()` (`src/web/routes/import_.py:326`)
ne voit plus d'anomalie et autorise `POST /import/store` sur cette saison, en
contradiction directe avec le message d'erreur affiché (« Relance un scan avant
de ranger cette saison »).
Un échec = le garde-fou anti-rangement a été levé malgré l'échec de `validate_season`.
"""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlmodel import Session, SQLModel, create_engine

from src.core.entities.video import PendingValidation, VideoFile
from src.services.anomaly_detector import ExcessEpisodeGroup
from src.services.season_split import SplitProposal, SplitSource, SplitTarget
from src.web.routes.import_ import _unchecked_seasons_message
from src.web.season_split import SplitProgress, run_split


def test_failed_validate_season_still_blocks_store(tmp_path: Path):
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)

    p1 = tmp_path / "Show.S01E01.mkv"
    p2 = tmp_path / "Show.S01E02.mkv"
    merged = tmp_path / "Show.S01E01.FUSION.mkv"
    for p in (p1, p2, merged):
        p.write_bytes(b"x")

    pv1 = PendingValidation(
        id="10", video_file=VideoFile(id="10", path=p1, filename=p1.name)
    )
    pv2 = PendingValidation(
        id="11", video_file=VideoFile(id="11", path=p2, filename=p2.name)
    )
    proposal = SplitProposal(
        targets=[
            SplitTarget(
                episode=1,
                title="Pilot",
                runtime=45,
                sources=(
                    SplitSource(pending=pv1, path=p1, episode=1, minutes=22.0),
                    SplitSource(pending=pv2, path=p2, episode=2, minutes=23.0),
                ),
            )
        ]
    )
    group = ExcessEpisodeGroup(
        tvdb_id=999,
        series_title="Test Show",
        series_year=2020,
        season_number=1,
        tvdb_count=1,
        pendings=[pv2],
        season_pendings=[pv1, pv2],
        split=proposal,
    )

    workflow_progress = SimpleNamespace(error=None, anomaly_groups=[group])
    app_state = SimpleNamespace(workflow_progress=workflow_progress)

    with Session(engine) as session:
        pending_repo = MagicMock()
        pending_repo._session = session
        container = MagicMock()
        container.pending_validation_repository.return_value = pending_repo

        progress = SplitProgress(label="Test Show · Saison 1", total=1)

        with (
            patch("src.web.season_split.run_merges", return_value={1: merged}),
            patch(
                "src.web.season_split.validate_season",
                new=AsyncMock(side_effect=RuntimeError("erreur disque simulée")),
            ),
        ):
            asyncio.run(run_split(app_state, container, group, progress))

    transfers = [{"is_series": True, "pending": pv1}]
    guard_msg = _unchecked_seasons_message(app_state, transfers)
    print(f"progress.message = {progress.message!r}")
    print(
        f"anomaly_groups restants = {len(app_state.workflow_progress.anomaly_groups)}"
    )
    print(f"_unchecked_seasons_message = {guard_msg!r}")

    assert guard_msg != "", (
        "le garde-fou anti-rangement a été levé alors que validate_season a échoué"
    )
