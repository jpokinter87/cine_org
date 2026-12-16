"""Reconnaissance de la machine maître (actions réservées : corbeille, sandbox…)."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, create_engine

from src.web.deps import is_master_request


def _request(client_host, server_host="192.168.1.15"):
    return SimpleNamespace(
        client=SimpleNamespace(host=client_host) if client_host else None,
        scope={"server": (server_host, 8000)},
    )


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_boucle_locale_est_maitre(host):
    assert is_master_request(_request(host))


def test_adresse_reseau_du_serveur_lui_meme_est_maitre():
    """Navigateur du serveur ouvert sur http://192.168.1.15:8000."""
    assert is_master_request(_request("192.168.1.15"))


def test_autre_poste_du_reseau_n_est_pas_maitre():
    assert not is_master_request(_request("192.168.1.42"))


def test_sans_client_n_est_pas_maitre():
    assert not is_master_request(_request(None))


def test_restauration_corbeille_acceptee_depuis_l_ip_reseau_du_serveur(tmp_path):
    from src.infrastructure.persistence import database
    from src.web.app import app

    engine = create_engine(f"sqlite:///{tmp_path}/test.db")
    SQLModel.metadata.create_all(engine)
    database._engine = engine

    serveur = TestClient(
        app, base_url="http://192.168.1.15:8000", client=("192.168.1.15", 41806)
    )
    distant = TestClient(
        app, base_url="http://192.168.1.15:8000", client=("192.168.1.42", 41806)
    )
    assert distant.post("/library/trash/99999/restore").status_code == 403
    assert serveur.post("/library/trash/99999/restore").status_code == 404
