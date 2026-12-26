"""Vérification par le générique, lancée depuis l'écran Import (tâche de fond)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from loguru import logger

from src.core.entities.video import PendingValidation
from src.core.ports.api_clients import SearchResult
from src.services.credits_analyzer import CreditsVerdict, verify_by_credits
from src.utils.helpers import parse_candidates

# Candidats comparés : le résultat ne vaut plus rien s'ils changent.
CandidateKeys = frozenset[tuple[str, str]]


def candidate_keys(candidates: list[SearchResult]) -> CandidateKeys:
    """Identité des candidats d'un fichier (source, id)."""
    return frozenset((c.source, c.id) for c in candidates)


@dataclass
class CreditsCheck:
    """Lecture du générique d'un fichier ; ``verdict`` une fois terminée."""

    pending_id: str
    keys: CandidateKeys
    verdict: Optional[CreditsVerdict] = None


@dataclass
class CreditsChecks:
    """Lecture en cours et résultats, gardés en mémoire jusqu'au redémarrage."""

    running: Optional[CreditsCheck] = None
    done: dict[str, CreditsCheck] = field(default_factory=dict)

    def verdict_for(
        self, pending_id: str, candidates: list[SearchResult]
    ) -> Optional[CreditsVerdict]:
        """Résultat d'un fichier, sauf si ses candidats ont changé depuis."""
        check = self.done.get(pending_id)
        if check is None or check.keys != candidate_keys(candidates):
            return None
        return check.verdict

    def is_running(self, pending_id: str) -> bool:
        """Vrai si la lecture en cours concerne ce fichier."""
        return self.running is not None and self.running.pending_id == pending_id


def get_checks(app_state) -> CreditsChecks:
    """Vérifications de l'application, créées au premier appel."""
    checks = getattr(app_state, "credits_checks", None)
    if checks is None:
        checks = app_state.credits_checks = CreditsChecks()
    return checks


async def run_check(
    checks: CreditsChecks, service, pending: PendingValidation, is_series: bool
) -> None:
    """
    Lit le générique et range le résultat ; ne lève jamais.

    ``checks.running`` doit désigner ce fichier avant l'appel. Rien n'est validé.
    """
    check = checks.running
    try:
        check.verdict = await verify_by_credits(
            pending.video_file.path,
            parse_candidates(pending.candidates),
            service.get_credit_names,
            is_series=is_series,
        )
    except Exception as exc:
        logger.exception("Lecture du générique échouée : {}", exc)
        check.verdict = CreditsVerdict(reason=f"la lecture a échoué ({exc})")
    finally:
        if check.verdict is not None:
            checks.done[check.pending_id] = check
        # Oublier les fichiers sortis de l'arbitrage depuis
        try:
            waiting = {p.id for p in service.list_pending()} | {check.pending_id}
            for pending_id in set(checks.done) - waiting:
                del checks.done[pending_id]
        except Exception as exc:
            logger.warning("Anciens résultats de générique conservés : {}", exc)
        checks.running = None
