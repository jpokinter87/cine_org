"""Tests Lot 2 (point 3.3) : page /config étendue (Jellyfin, Deluge, Sandbox, Hardlinks)
et tests de connexion HTMX."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from src.web.routes import config as config_mod


@pytest.fixture
def isolated_config(tmp_path: Path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "CINEORG_TMDB_API_KEY=secret_tmdb_1234\n"
        "CINEORG_JELLYFIN_API_KEY=secret_jf_9876\n"
        "CINEORG_DELUGE_PASSWORD=secret_dlg_5555\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config_mod, "_ENV_FILE", env_file)
    monkeypatch.setenv("CINEORG_TMDB_API_KEY", "secret_tmdb_1234")
    monkeypatch.setenv("CINEORG_JELLYFIN_API_KEY", "secret_jf_9876")
    monkeypatch.setenv("CINEORG_DELUGE_PASSWORD", "secret_dlg_5555")
    monkeypatch.setenv("CINEORG_DELUGE_USERNAME", "localclient")
    monkeypatch.setenv("CINEORG_DELUGE_HOST", "127.0.0.1")
    monkeypatch.setenv("CINEORG_DELUGE_PORT", "58846")
    return env_file


@pytest.fixture
def master_client(isolated_config: Path) -> TestClient:
    app = FastAPI()
    app.include_router(config_mod.router)
    app.state.container = MagicMock()
    return TestClient(app, client=("127.0.0.1", 50000))


def test_config_page_exposes_jellyfin_deluge_sandbox_hardlinks_and_masks_secrets(
    master_client: TestClient,
):
    resp = master_client.get("/config")
    assert resp.status_code == 200
    html = resp.text

    for field_name in (
        'name="sandbox_dir"',
        'name="hardlink_retention_days"',
        'name="jellyfin_url"',
        'name="jellyfin_api_key"',
        'name="jellyfin_dir"',
        'name="jellyfin_partage_dir"',
        'name="deluge_host"',
        'name="deluge_port"',
        'name="deluge_username"',
        'name="deluge_password"',
    ):
        assert field_name in html, f"{field_name} absent de /config"

    # Jamais de secrets en clair dans le HTML
    assert "secret_tmdb_1234" not in html
    assert "secret_jf_9876" not in html
    assert "secret_dlg_5555" not in html

    # Boutons de test de connexion présents
    for svc in ("tmdb", "tvdb", "jellyfin", "deluge"):
        assert f"/config/test-connection/{svc}" in html


def test_config_save_preserves_masked_secrets_and_writes_new_fields(
    master_client: TestClient, isolated_config: Path
):
    resp = master_client.post(
        "/config",
        data={
            "downloads_dir": "/tmp/dl",
            "storage_dir": "/tmp/st",
            "video_dir": "/tmp/vi",
            "hardlink_retention_days": "120",
            "jellyfin_url": "http://127.0.0.1:8096",
            "jellyfin_api_key": "••••9876",
            "deluge_host": "127.0.0.1",
            "deluge_port": "58846",
            "deluge_username": "localclient",
            "deluge_password": "",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    env_text = isolated_config.read_text(encoding="utf-8")
    assert "CINEORG_HARDLINK_RETENTION_DAYS=120" in env_text
    assert "CINEORG_JELLYFIN_URL=http://127.0.0.1:8096" in env_text
    # Secrets masqués/vides ne doivent pas écraser les valeurs existantes
    assert "CINEORG_JELLYFIN_API_KEY=secret_jf_9876" in env_text
    assert "CINEORG_DELUGE_PASSWORD=secret_dlg_5555" in env_text


def test_config_save_rejects_invalid_deluge_port_and_retention(
    master_client: TestClient,
):
    resp = master_client.post(
        "/config",
        data={
            "downloads_dir": "/tmp/dl",
            "storage_dir": "/tmp/st",
            "video_dir": "/tmp/vi",
            "hardlink_retention_days": "0",
            "deluge_port": "99999",
        },
    )
    assert resp.status_code == 200
    assert "Doit être supérieur à 0" in resp.text
    assert "1 et 65535" in resp.text


def test_connection_endpoint_requires_master():
    app = FastAPI()
    app.include_router(config_mod.router)
    remote = TestClient(app, client=("192.168.1.42", 50000))
    assert remote.post("/config/test-connection/tmdb").status_code == 403


def test_connection_endpoint_rejects_unknown_service(master_client: TestClient):
    resp = master_client.post("/config/test-connection/unknown")
    assert resp.status_code == 400


def test_connection_jellyfin_success_and_error(master_client: TestClient):
    with patch.object(
        config_mod,
        "_probe_service",
        new=AsyncMock(return_value=(True, "Jellyfin joignable (0 session active)")),
    ):
        ok = master_client.post("/config/test-connection/jellyfin")
        assert ok.status_code == 200
        assert "Jellyfin joignable" in ok.text
        assert "config-test-ok" in ok.text

    with patch.object(
        config_mod,
        "_probe_service",
        new=AsyncMock(return_value=(False, "Connexion refusée")),
    ):
        err = master_client.post("/config/test-connection/jellyfin")
        assert err.status_code == 200
        assert "Connexion refusée" in err.text
        assert "config-test-err" in err.text
