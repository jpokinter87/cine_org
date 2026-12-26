"""Garde-fou : les tests ne doivent jamais écrire dans la base de l'utilisateur."""

from pathlib import Path

from src.config import Settings
from src.infrastructure.persistence.database import get_engine

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_default_database_is_outside_the_project():
    """Un test qui n'injecte pas de base reçoit une base temporaire."""
    for url in (Settings().database_url, str(get_engine().url)):
        path = Path(url.removeprefix("sqlite:///")).resolve()
        assert not path.is_relative_to(_PROJECT_ROOT), url
