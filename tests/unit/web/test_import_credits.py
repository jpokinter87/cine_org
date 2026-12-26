"""Tests : « Vérifier par le générique » dans l'écran Import."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from src.core.entities.video import PendingValidation, VideoFile
from src.services.credits_analyzer import CreditsCandidate, decide, decide_movie
from src.utils.helpers import parse_candidates
from src.web import credits_check
from src.web.routes import import_ as import_mod
from src.web.routes.workflow import WorkflowProgress

NAMES = ("Christopher Reeve", "Margot Kidder")


def _pending(pid="p1"):
    filename = f"Superman.{pid}.mkv"
    return PendingValidation(
        id=pid,
        video_file=VideoFile(id=pid, path=Path(f"/dl/{filename}"), filename=filename),
        candidates=[
            {"id": i, "title": "Superman", "year": y, "source": "tmdb", "score": s}
            for i, y, s in (("new", 2025, 90.0), ("old", 1978, 80.0))
        ],
    )


def _verdict(lines, film=False):
    new, old = parse_candidates(_pending().candidates)
    candidates = [CreditsCandidate(new, ("David Corenswet",))]
    candidates.append(CreditsCandidate(old, NAMES))
    return (
        decide_movie(candidates, lines, "Superman")
        if film
        else decide(candidates, lines)
    )


@pytest.fixture
def start(make_client, monkeypatch):
    """Client dont la lecture du générique rend le verdict choisi."""

    def _start(verdict=None, delay=0.0, missing="", pendings=None):
        async def verify(*args, **kwargs):
            await asyncio.sleep(delay)
            if isinstance(verdict, Exception):
                raise verdict
            return verdict

        monkeypatch.setattr(credits_check, "verify_by_credits", verify)
        monkeypatch.setattr(import_mod, "missing_prerequisites", lambda: missing)
        client, service, _ = make_client(pendings or [_pending()])
        service.get_credit_names = None
        return client, service

    return _start


def _finish(client, pid="p1"):
    """Attend la fin de la lecture, comme la page qui interroge le serveur."""
    for _ in range(100):
        response = client.get(f"/import/item/{pid}/credits")
        if response.status_code == 200:
            return response.text
        time.sleep(0.02)
    raise AssertionError("lecture jamais terminée")


def test_recommande_sans_rien_valider(start):
    client, service = start(_verdict(NAMES), delay=0.05)
    with client:
        html = client.post("/import/item/p1/credits").text
        assert "Lecture du générique…" in html
        assert client.get("/import/item/p1/credits").status_code == 204
        html = _finish(client)
    assert "Le générique désigne Superman (1978)" in html
    assert "Christopher Reeve, Margot Kidder" in html
    assert "Générique : 2 noms" in html
    # Le candidat désigné passe en tête, avant le mieux noté
    assert html.index('data-candidate-id="old"') < html.index('data-candidate-id="new"')
    assert service.validated_calls == []


def test_recommandation_par_l_annee(start):
    client, _ = start(_verdict(["© 1978 Warner"], film=True))
    with client:
        client.post("/import/item/p1/credits")
        html = _finish(client)
    assert "Générique : © 1978" in html
    assert "Copyright le plus récent : 1978" in html


def test_absence_de_conclusion_motivee(start):
    client, _ = start(_verdict(NAMES[:1]))
    with client:
        client.post("/import/item/p1/credits")
        html = _finish(client)
    assert "ne permet pas de conclure" in html
    assert "un seul nom retrouvé" in html
    assert "Générique :" not in html


def test_echec_de_lecture_affiche(start):
    client, _ = start(RuntimeError("disque absent"))
    with client:
        client.post("/import/item/p1/credits")
        assert "disque absent" in _finish(client)


def test_resultat_garde_puis_efface_si_les_candidats_changent(start):
    pending = _pending()
    client, _ = start(_verdict(NAMES), pendings=[pending])
    with client:
        client.post("/import/item/p1/credits")
        _finish(client)
        assert "Le générique désigne" in client.get("/import/item/p1").text
        pending.candidates = pending.candidates[:1]
        assert "Le générique désigne" not in client.get("/import/item/p1").text


def test_une_seule_lecture_a_la_fois(start):
    client, _ = start(
        _verdict(NAMES), delay=0.3, pendings=[_pending("p1"), _pending("p2")]
    )
    with client:
        client.post("/import/item/p1/credits")
        html = client.post("/import/item/p2/credits").text
        assert "déjà en cours de lecture" in html
        assert "Superman.p2.mkv" in html  # on peut arbitrer l'autre fichier
        assert "Lecture du générique…" not in html
        _finish(client)


def test_refuse_pendant_un_scan(start):
    client, _ = start(_verdict(NAMES))
    client.app.state.workflow_progress = WorkflowProgress()
    with client:
        html = client.post("/import/item/p1/credits").text
    assert "Un scan est en cours" in html
    assert "Lecture du générique…" not in html


def test_outil_absent_desactive_le_bouton(start):
    client, _ = start(missing="Tesseract est absent (sudo apt install …)")
    html = client.get("/import/item/p1").text
    assert 'disabled title="Indisponible : Tesseract est absent' in html
