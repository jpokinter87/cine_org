"""Tests : « Changer » un prêt et trancher un doublon dans l'écran Import."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from src.core.entities.video import ValidationStatus

from test_import_item import _cand, _pv


def _validated(pid, filename, cand):
    p = _pv(pid, filename, [cand])
    p.validation_status = ValidationStatus.VALIDATED
    p.selected_candidate_id = cand["id"]
    return p


def _transfer(p, title, year, rel, **extra):
    return {
        "pending": p,
        "source": p.video_file.path,
        "destination": Path("/st") / rel,
        "new_filename": Path(rel).name,
        "is_series": extra.pop("is_series", False),
        "title": title,
        "year": year,
        **extra,
    }


@pytest.fixture
def client_with(make_client):
    def _make(pendings, batch):
        client, service, stale = make_client(pendings)

        def reset_to_pending(p):
            p.validation_status = ValidationStatus.PENDING
            p.selected_candidate_id = None

        service.reset_to_pending = reset_to_pending
        client.app.state.transfer_batch = batch
        return client, service

    return _make


def test_changer_un_episode_renvoie_toute_la_serie(client_with):
    c = _cand("81189", "Breaking Bad", 2008, source="tvdb")
    e1 = _validated("e1", "Breaking.Bad.S01E01.mkv", c)
    e2 = _validated("e2", "Breaking.Bad.S01E02.mkv", c)
    other = _validated("f1", "Anora.2024.mkv", _cand("5", "Anora", 2024))
    batch = [
        _transfer(
            e1, "Breaking Bad", 2008, "Séries/B/x/e1.mkv", is_series=True, season_num=1
        ),
        _transfer(
            e2, "Breaking Bad", 2008, "Séries/B/x/e2.mkv", is_series=True, season_num=1
        ),
        _transfer(other, "Anora", 2024, "Films/Comédie/A/Anora (2024).mkv"),
    ]
    client, _ = client_with([e1, e2, other], batch)

    resp = client.post("/import/item/e2/change")

    assert e1.validation_status == ValidationStatus.PENDING
    assert e2.validation_status == ValidationStatus.PENDING
    assert [t["pending"].id for t in client.app.state.transfer_batch] == ["f1"]
    # On arbitre directement le fichier renvoyé
    assert 'id="import-item"' in resp.text
    assert "Breaking.Bad.S01E02.mkv" in resp.text


def _dup_match(recommended="new"):
    quality = SimpleNamespace(
        existing_score=58.0,
        new_score=87.0,
        recommended=recommended,
        existing_breakdown={"resolution": "1080p", "video_codec": "x264"},
        new_breakdown={"resolution": "2160p", "video_codec": "HEVC"},
    )
    return SimpleNamespace(
        existing_title="Heat (1995)",
        existing_dir=Path("/st/Films/Policier/H"),
        similarity_reason="Même titre et même année",
        existing_files=[
            SimpleNamespace(path=Path("/vi/Heat.mkv"), size_bytes=1_000_000)
        ],
        quality=quality,
    )


def test_carte_doublon_propose_le_choix_recommande_et_comparer(client_with):
    v = _validated("v1", "Heat.1995.mkv", _cand("10", "Heat", 1995))
    batch = [
        _transfer(
            v,
            "Heat",
            1995,
            "Films/Policier/H/Heat (1995).mkv",
            has_duplicate=True,
            duplicate_match=_dup_match("new"),
        )
    ]
    client, _ = client_with([v], batch)
    html = client.get("/import/overview").text
    assert "Garder le nouveau ★" in html
    assert "Comparer…" in html
    assert 'data-quality-new="87.0"' in html
    assert "1080p x264 (58) · nouveau 2160p HEVC (87)" in html


def test_doublon_tranche_passe_en_pret(client_with):
    v = _validated("v1", "Heat.1995.mkv", _cand("10", "Heat", 1995))
    batch = [
        _transfer(
            v,
            "Heat",
            1995,
            "Films/Policier/H/Heat (1995).mkv",
            has_duplicate=True,
            duplicate_match=_dup_match(),
        )
    ]
    client, _ = client_with([v], batch)

    resp = client.post(
        "/import/duplicate",
        data={"title": "Heat", "year": "1995", "choice": "keep_new"},
    )

    assert batch[0]["duplicate_resolution"] == "keep_new"
    assert "1 prêt sera rangé" in resp.text
    assert "Garder le nouveau ★" not in resp.text
