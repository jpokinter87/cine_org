"""Tests : saison mal découpée, du scan à la renumérotation (base réelle)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine
from sqlmodel.pool import StaticPool

from src.core.entities.video import PendingValidation, ValidationStatus, VideoFile
from src.core.ports.api_clients import EpisodeDetails, SearchResult
from src.core.value_objects.media_info import MediaInfo
from src.infrastructure.persistence.repositories.pending_validation_repository import (
    SQLModelPendingValidationRepository,
)
from src.infrastructure.persistence.repositories.video_file_repository import (
    SQLModelVideoFileRepository,
)
from src.services import season_split, split_apply
from src.services.episode_remap import find_remap, resolve_series_info
from src.services.split_merger import MediaProbe, MergeError, Track
from src.services.validation import ValidationService
from src.web.routes import import_ as import_mod
from src.web.routes import workflow as workflow_mod
from src.web.routes.workflow import WorkflowProgress, _run_web_workflow

CANDIDATE = {"id": "77", "title": "Defi", "year": 2013, "score": 99.0, "source": "tvdb"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Saison de 4 fichiers (45, 43, 44, 44 min) pour 3 épisodes (85, 45, 45)."""
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    SQLModel.metadata.create_all(engine)
    session = Session(engine)
    pending_repo = SQLModelPendingValidationRepository(session)
    video_repo = SQLModelVideoFileRepository(session)

    tvdb = MagicMock(_api_key="k")
    tvdb.search = AsyncMock(
        return_value=[SearchResult(id="77", title="Defi", year=2013, source="tvdb")]
    )
    tvdb.get_season_episode_count = AsyncMock(return_value=3)
    tvdb.get_season_names = AsyncMock(return_value={})
    tvdb.get_details = AsyncMock(return_value=SimpleNamespace(title="Defi"))
    tvdb.get_all_episodes = AsyncMock(
        return_value=[
            EpisodeDetails(str(n), f"Titre {n}", 1, n, runtime=r)
            for n, r in ((1, 85), (2, 45), (3, 45))
        ]
    )
    service = ValidationService(pending_repo, MagicMock(), tvdb_client=tvdb)

    results = []
    for n, minutes in enumerate((45, 43, 44, 44), 1):
        path = tmp_path / f"Defi.S01E{n:02d}.mkv"
        path.write_bytes(b"v" * n)
        results.append(
            SimpleNamespace(
                video_file=VideoFile(
                    path=path,
                    filename=path.name,
                    media_info=MediaInfo(duration_seconds=minutes * 60),
                )
            )
        )

    async def _create(result, *_, **__):
        return result.video_file, PendingValidation(
            video_file=result.video_file, candidates=[dict(CANDIDATE)]
        )

    monkeypatch.setattr(workflow_mod, "create_pending_validation", _create)
    track = Track(0, "video", ("video", "hevc"), "vidéo")
    monkeypatch.setattr(
        season_split.propose_split,
        "__defaults__",
        (lambda p: MediaProbe(p, 1.0, 0.04, (track,)),),
    )

    def _merge(parts, output):
        output.write_bytes(b"".join(p.read_bytes() for p in parts))
        return output

    monkeypatch.setattr(split_apply, "merge_parts", _merge)
    monkeypatch.setattr(import_mod, "ensure_batch_fresh", lambda *_: None)

    scanner = MagicMock(incomplete_files=[])
    scanner.scan_downloads.side_effect = lambda **_: iter(results)
    scanner.scan_undersized_files.side_effect = lambda **_: iter([])
    container = MagicMock()
    container.scanner_service.return_value = scanner
    container.validation_service.return_value = service
    container.pending_validation_repository.return_value = pending_repo
    container.video_file_repository.return_value = video_repo
    container.tvdb_client.return_value = tvdb
    container.media_info_extractor.return_value.extract.return_value = MediaInfo(
        duration_seconds=88 * 60
    )
    container.config.return_value = SimpleNamespace(
        storage_dir=tmp_path / "st", video_dir=tmp_path / "vi"
    )
    app = FastAPI()
    app.include_router(import_mod.router)
    app.state.container = container
    app.state.transfer_batch = []
    yield SimpleNamespace(
        app=app, container=container, service=service, session=session, dir=tmp_path
    )
    session.close()


def _scan(env) -> WorkflowProgress:
    progress = WorkflowProgress()
    asyncio.run(_run_web_workflow(env.container, "all", progress))
    assert progress.error is None
    env.app.state.workflow_progress = progress
    return progress


def _confirm(env) -> str:
    """Clique sur « Fusionner et renuméroter » et attend la fin."""
    with TestClient(env.app, client=("127.0.0.1", 50000)) as client:
        page = client.get("/import/overview").text
        assert "Fusionner et renuméroter" in page
        assert "E01 (45 min) + E02 (43 min)" in page
        response = client.post("/import/split", data={"tvdb_id": 77, "season": 1})
        assert "Fusion en cours" in response.text
        for _ in range(500):
            if client.get("/import/split/progress").status_code == 200:
                break
        return client.get("/import/split/progress").text


def _numbers(env) -> dict[str, tuple[int, int]]:
    return {
        p.video_file.filename: resolve_series_info(env.session, p.video_file)
        for p in env.service.list_validated()
    }


def test_saison_en_excedent_jamais_validee_seule(env):
    progress = _scan(env)
    assert progress.auto_validated == 0
    assert len(env.service.list_pending()) == 4
    assert [g.can_merge for g in progress.anomaly_groups] == [True]


def test_episode_valide_automatiquement_avant_repasse_en_attente(env):
    """File issue d'une version antérieure : E01 à E03 étaient déjà « Prêts »."""
    _scan(env)
    for pending in env.service.list_pending()[:3]:
        pending.validation_status = ValidationStatus.VALIDATED
        pending.auto_validated = True
        env.service._pending_repo.save(pending)
    _scan(env)
    assert env.service.list_validated() == []


def test_un_clic_fusionne_et_renumerote(env):
    _scan(env)
    page = _confirm(env)
    assert "3 épisode(s) renuméroté(s)" in page
    assert _numbers(env) == {
        "Defi.S01E01.FUSION.mkv": (1, 1),
        "Defi.S01E03.mkv": (1, 2),
        "Defi.S01E04.mkv": (1, 3),
    }
    assert env.service.list_pending() == []
    assert (env.dir / "Defi.S01E01.mkv").exists()
    assert env.app.state.workflow_progress.anomaly_groups == []


def test_echec_de_fusion_ne_change_rien(env, monkeypatch):
    _scan(env)

    def _fail(*_):
        raise MergeError("espace disque insuffisant")

    monkeypatch.setattr(split_apply, "merge_parts", _fail)
    page = _confirm(env)
    assert "espace disque insuffisant" in page
    assert len(env.service.list_pending()) == 4
    assert find_remap(env.session, env.dir / "Defi.S01E03.mkv") is None
    assert "Fusionner et renuméroter" in page


def test_fusionne_disparu_remet_la_saison_en_attente(env):
    _scan(env)
    _confirm(env)
    (env.dir / "Defi.S01E01.FUSION.mkv").unlink()
    progress = _scan(env)
    assert len(env.service.list_pending()) == 4
    assert progress.anomaly_groups[0].can_merge


def test_scan_refuse_pendant_une_fusion(env):
    env.app.state.split_progress = SimpleNamespace(complete=False)
    with TestClient(env.app, client=("127.0.0.1", 50000)) as client:
        assert "Une fusion est en cours" in client.post("/import/scan").text
        assert "Une fusion est en cours" in client.post("/import/store").text
        assert client.get("/import/split/progress").status_code == 204


def test_lot_de_rangement_utilise_les_numeros_retenus(env):
    """Le lot préparé range E03 en S01E02, avec le titre TVDB de l'épisode 2."""
    from src.adapters.cli.batch_builder import build_transfers_batch
    from src.infrastructure.persistence.repositories.series_repository import (
        SQLModelSeriesRepository,
    )
    from src.services.organizer import OrganizerService
    from src.services.renamer import RenamerService

    _scan(env)
    _confirm(env)
    container = env.container
    container.renamer_service.return_value = RenamerService()
    container.organizer_service.return_value = OrganizerService()
    container.series_repository.return_value = SQLModelSeriesRepository(env.session)
    container.tmdb_client.return_value = None
    tvdb = container.tvdb_client.return_value
    tvdb.source = "tvdb"
    tvdb.get_details = AsyncMock(return_value=None)
    tvdb.get_episode_details = AsyncMock(
        side_effect=lambda _id, s, e: EpisodeDetails(str(e), f"Titre {e}", s, e)
    )
    batch = asyncio.run(
        build_transfers_batch(
            env.service.list_validated(), container, env.dir / "st", env.dir / "vi"
        )
    )
    retained = {t["source"].name: t["episode"] for t in batch}
    assert {k: (e.episode_number, e.title) for k, e in retained.items()} == {
        "Defi.S01E01.FUSION.mkv": (1, "Titre 1"),
        "Defi.S01E03.mkv": (2, "Titre 2"),
        "Defi.S01E04.mkv": (3, "Titre 3"),
    }
    assert all(not e.is_extra for e in retained.values())


def test_process_met_aussi_la_saison_de_cote(env):
    """Commande process : tous les fichiers exclus de la validation automatique."""
    _scan(env)
    pending = env.service.list_pending()
    excess = asyncio.run(env.service.collect_excess_seasons(pending))
    assert excess.pending_ids == {p.id for p in pending}
    assert "fusion proposée" in excess.labels[0]


def test_decoupage_alternatif_accepte_n_est_plus_signale(env):
    from src.infrastructure.persistence.models import SeasonOverrideModel

    env.session.add(SeasonOverrideModel(tvdb_id=77, season_number=1, episode_count=4))
    env.session.commit()
    progress = _scan(env)
    assert progress.anomaly_groups == []


def test_echec_apres_fusion_bloque_le_rangement(env):
    """Audit C3 : un échec après la fusion ne lève pas le garde-fou, un scan répare."""
    _scan(env)
    extract = env.container.media_info_extractor.return_value.extract
    extract.side_effect = OSError("NAS injoignable")
    page = _confirm(env)
    assert "Relance un scan" in page
    state = env.app.state
    batch = [{"is_series": True, "pending": SimpleNamespace(id="inconnu")}]
    assert "Rescanner" in import_mod._unchecked_seasons_message(state, batch)
    # Lecture en échec avant toute écriture : la file est intacte
    assert len(env.service.list_pending()) == 4
