"""
Service de validation orchestrant la logique metier de validation automatique et manuelle.

Le ValidationService centralise les regles de validation (seuil 85%, unicite)
dans un service reutilisable par le CLI et le futur Web.

Responsabilites:
- Auto-validation des fichiers avec score >= 85% et candidat unique
- Selection manuelle d'un candidat parmi les resultats
- Recherche manuelle par titre ou ID externe
- Gestion des statuts (pending, validated, rejected)
"""

import re
from typing import TYPE_CHECKING, Optional

from loguru import logger

from src.core.entities.video import PendingValidation, ValidationStatus
from src.core.ports.api_clients import MediaDetails, SearchResult
from src.infrastructure.persistence.repositories.pending_validation_repository import (
    SQLModelPendingValidationRepository,
)
from src.services.matcher import MatcherService
from src.utils.helpers import filename_title, parse_candidates

if TYPE_CHECKING:
    from src.services.anomaly_detector import ExcessSeasons
    from src.services.season_remap import SeasonRemap


# Seuil d'auto-validation (score minimum en pourcentage)
THRESHOLD = 85
# Seuil eleve pour auto-validation avec plusieurs candidats
HIGH_CONFIDENCE_THRESHOLD = 95
# Ecart en dessous duquel deux candidats sont consideres ex aequo (homonymes) :
# le tri par score ne departage plus, seul l'ordre de l'API tranche, ce qui
# n'est pas un critere fiable (TMDB classe par popularite).
AMBIGUITY_MARGIN = 2.0

# Formes acceptees des ID externes : la valeur part dans l'URL de l'API.
_NUMERIC_ID_RE = re.compile(r"[0-9]+")
_EXTERNAL_ID_RES = {
    "tmdb": _NUMERIC_ID_RE,
    "tvdb": _NUMERIC_ID_RE,
    "imdb": re.compile(r"tt[0-9]{7,}", re.IGNORECASE),
}


class ValidationService:
    """
    Service de validation pour le workflow de matching.

    Centralise la logique de validation automatique et manuelle des fichiers video.
    Utilise les clients API (TMDB/TVDB) pour la recherche et recuperation des details.

    Example:
        service = ValidationService(
            pending_repo=repo,
            matcher=MatcherService(),
            tmdb_client=tmdb_client,
            tvdb_client=tvdb_client,
        )

        # Auto-validation
        pending = await service.process_auto_validation(pending_item)

        # Validation manuelle
        details = await service.validate_candidate(pending_item, selected_candidate)

        # Recherche manuelle
        results = await service.search_manual("Avatar", year=2009)
    """

    def __init__(
        self,
        pending_repo: SQLModelPendingValidationRepository,
        matcher: MatcherService,
        tmdb_client: Optional[object] = None,
        tvdb_client: Optional[object] = None,
    ) -> None:
        """
        Initialise le service de validation.

        Args:
            pending_repo: Repository pour la persistance des validations
            matcher: Service de scoring pour calculer les correspondances
            tmdb_client: Client TMDB pour les films (optionnel)
            tvdb_client: Client TVDB pour les series (optionnel)
        """
        self._pending_repo = pending_repo
        self._matcher = matcher
        self._tmdb_client = tmdb_client
        self._tvdb_client = tvdb_client

    def should_auto_validate(self, candidates: list[SearchResult]) -> bool:
        """
        Determine si les candidats permettent une auto-validation.

        L'auto-validation est possible si:
        - Candidat unique avec score >= 85%
        - OU plusieurs candidats mais le premier a un score >= 95% (haute confiance)
          ET le deuxieme est nettement en retrait (ecart >= AMBIGUITY_MARGIN)

        Deux candidats ex aequo signalent des homonymes (ex: « The Killing »
        danoise de 2007 et sa reprise americaine de 2011) : le score ne les
        departage pas, la decision revient a l'utilisateur.

        Args:
            candidates: Liste des candidats avec leur score

        Returns:
            True si auto-validation possible, False sinon
        """
        if not candidates:
            return False

        # Cas 1: Candidat unique avec score >= 85%
        if len(candidates) == 1:
            return candidates[0].score >= THRESHOLD

        # Cas 2: Plusieurs candidats — évaluer les 2 meilleurs scores sur toute la liste
        # (pour les films, candidates peut être triée par proximité de durée et non par score)
        sorted_by_score = sorted(candidates, key=lambda c: c.score, reverse=True)
        best_score = sorted_by_score[0].score
        second_score = sorted_by_score[1].score

        # Ne pas auto-valider candidates[0] s'il n'est pas réellement le meilleur score
        if candidates[0].score < best_score:
            return False

        if best_score >= HIGH_CONFIDENCE_THRESHOLD:
            return best_score - second_score >= AMBIGUITY_MARGIN

        return False

    def collect_ambiguous_ids(self, pendings: list[PendingValidation]) -> set[str]:
        """
        Repere les fichiers d'un meme lot dont l'auto-validation eclaterait la serie.

        Les fichiers sont regroupes par titre extrait du nom de fichier. Si, au
        sein d'un groupe, les meilleurs candidats ne designent pas tous la meme
        fiche, l'ensemble du groupe est renvoye : aucun de ces fichiers ne doit
        etre auto-valide, la decision revient a l'utilisateur.

        Cas type : une saison plus longue que le canon de la fiche retenue fait
        basculer les derniers episodes sur une fiche homonyme (« The Killing »
        2011 pour S01E01-E13, 2007 pour S01E14-E20).

        Seuls les fichiers dont le meilleur candidat atteint le seuil de haute
        confiance sont pris en compte : un matching douteux isole ne doit pas
        bloquer tout un lot par ailleurs coherent. En revanche les fichiers
        ecartes par l'ex aequo comptent, sans quoi le lot serait juge coherent
        sur les seuls episodes hors canon.

        Args:
            pendings: Validations en attente du lot courant

        Returns:
            Ensemble des identifiants de PendingValidation a ne pas auto-valider
        """
        groups: dict[str, list[tuple[str, tuple[str, str]]]] = {}

        for pending in pendings:
            if not pending.id:
                continue
            candidates = self._parse_candidates(pending.candidates)
            if not candidates:
                continue
            # Fichier deja valide : la fiche retenue fait foi, quel que soit son score
            best = next(
                (c for c in candidates if c.id == pending.selected_candidate_id), None
            )
            if best is None:
                best = candidates[0]
                if best.score < HIGH_CONFIDENCE_THRESHOLD:
                    continue
            filename = pending.video_file.filename if pending.video_file else ""
            if not filename:
                continue
            title = filename_title(filename).lower().strip()
            if not title:
                continue
            groups.setdefault(title, []).append((pending.id, (best.id, best.source)))

        ambiguous: set[str] = set()
        for entries in groups.values():
            if len({ref for _, ref in entries}) > 1:
                ambiguous.update(pending_id for pending_id, _ in entries)

        return ambiguous

    async def process_auto_validation(
        self, pending: PendingValidation
    ) -> PendingValidation:
        """
        Traite l'auto-validation d'une entite PendingValidation.

        Si les conditions d'auto-validation sont remplies:
        - Met auto_validated=True
        - Met validation_status=VALIDATED
        - Met selected_candidate_id=candidat[0].id

        Args:
            pending: L'entite PendingValidation a traiter

        Returns:
            L'entite mise a jour (ou inchangee si auto-validation impossible)
        """
        # Convertir les candidats en SearchResult si necessaire
        candidates = self._parse_candidates(pending.candidates)

        if not self.should_auto_validate(candidates):
            return pending

        # Auto-validation possible
        pending.auto_validated = True
        pending.validation_status = ValidationStatus.VALIDATED
        pending.selected_candidate_id = candidates[0].id

        # Persister les changements
        return self._pending_repo.save(pending)

    def _parse_candidates(self, candidates: list) -> list[SearchResult]:
        """
        Parse les candidats depuis leur forme stockee en SearchResult.

        Delegue a src.utils.helpers.parse_candidates.
        """
        return parse_candidates(candidates)

    async def validate_candidate(
        self, pending: PendingValidation, candidate: SearchResult
    ) -> MediaDetails:
        """
        Valide un candidat selectionne et recupere ses details.

        Met a jour le statut de la validation et recupere les details
        complets du media depuis l'API appropriee.

        Args:
            pending: L'entite PendingValidation concernee
            candidate: Le candidat selectionne

        Returns:
            Les MediaDetails du candidat selectionne

        Raises:
            ValueError: Si le client API necessaire n'est pas disponible
            ValueError: Si les details ne peuvent pas etre recuperes
        """
        # Recuperer les details via le bon client
        details = await self._get_details_from_source(candidate.source, candidate.id)

        if details is None:
            raise ValueError(
                f"Impossible de recuperer les details pour {candidate.id} "
                f"depuis {candidate.source}"
            )

        # Mettre a jour le statut
        pending.validation_status = ValidationStatus.VALIDATED
        pending.selected_candidate_id = candidate.id

        # S'assurer que le candidat est dans la liste (pour les auto-validations)
        candidate_ids = [
            c.id if hasattr(c, "id") else c.get("id", "") for c in pending.candidates
        ]
        if candidate.id not in candidate_ids:
            # Ajouter le candidat sous forme de dict pour la serialisation
            pending.candidates.append(
                {
                    "id": candidate.id,
                    "title": candidate.title,
                    "year": candidate.year,
                    "score": candidate.score,
                    "source": candidate.source,
                }
            )

        # Persister les changements
        self._pending_repo.save(pending)

        return details

    async def _get_details_from_source(
        self, source: str, media_id: str
    ) -> Optional[MediaDetails]:
        """
        Recupere les details d'un media depuis la source appropriee.

        Args:
            source: Identifiant de la source ("tmdb" ou "tvdb")
            media_id: ID du media dans la source

        Returns:
            MediaDetails ou None si non trouve ou client non disponible
        """
        if source in ("tmdb", "tmdb_tv"):
            if self._tmdb_client is None:
                return None
            # Verifier si le client a une api_key valide
            api_key = getattr(self._tmdb_client, "_api_key", None)
            if not api_key:
                return None
            if source == "tmdb_tv":
                return await self._tmdb_client.get_tv_details(media_id)
            return await self._tmdb_client.get_details(media_id)

        elif source == "tvdb":
            if self._tvdb_client is None:
                return None
            # Verifier si le client a une api_key valide
            api_key = getattr(self._tvdb_client, "_api_key", None)
            if not api_key:
                return None
            return await self._tvdb_client.get_details(media_id)

        return None

    async def get_credit_names(self, source: str, media_id: str) -> tuple[str, ...]:
        """
        Recupere les noms attendus au generique d'un candidat.

        Args:
            source: Identifiant de la source ("tmdb", "tmdb_tv" ou "tvdb")
            media_id: ID du media dans la source

        Returns:
            Noms du casting, vide si le client n'est pas disponible
        """
        client = self._tvdb_client if source == "tvdb" else self._tmdb_client
        if client is None or not getattr(client, "_api_key", None):
            return ()
        if source == "tmdb_tv":
            return await client.get_tv_credit_names(media_id)
        return await client.get_credit_names(media_id)

    def reject_pending(self, pending: PendingValidation) -> PendingValidation:
        """
        Rejette une validation en attente.

        Met le statut a REJECTED, ce qui indique que l'utilisateur
        a decide de ne pas valider ce fichier.

        Args:
            pending: L'entite PendingValidation a rejeter

        Returns:
            L'entite mise a jour avec status=REJECTED
        """
        pending.validation_status = ValidationStatus.REJECTED
        return self._pending_repo.save(pending)

    def reset_to_pending(self, pending: PendingValidation) -> PendingValidation:
        """
        Remet une validation en statut pending pour re-validation manuelle.

        Utilisé pour corriger une auto-validation erronée : le fichier
        retourne dans la file d'attente de validation.

        Args:
            pending: L'entite PendingValidation a remettre en attente

        Returns:
            L'entite mise a jour avec status=PENDING
        """
        pending.validation_status = ValidationStatus.PENDING
        pending.selected_candidate_id = None
        pending.auto_validated = False
        return self._pending_repo.save(pending)

    async def search_manual(
        self,
        query: str,
        is_series: bool = False,
        year: Optional[int] = None,
    ) -> list[SearchResult]:
        """
        Effectue une recherche manuelle par titre.

        Permet a l'utilisateur de rechercher un media par titre
        si les resultats automatiques ne correspondent pas.

        Les series sont cherchees directement sur TVDB (l'API v4 a restaure la
        recherche par nom que la v3 avait retiree) : les candidats portent donc
        leur identifiant TVDB natif, et tout l'aval (episodes, completude) reste
        sur TVDB par ID — meme chemin que le workflow ``process``.

        Args:
            query: Titre a rechercher
            is_series: True pour chercher une serie, False pour un film
            year: Annee optionnelle pour filtrer les resultats

        Returns:
            Liste des resultats de recherche (vide si client non disponible)
        """
        if is_series:
            if self._tvdb_client is None:
                return []
            # Verifier si le client a une api_key valide
            api_key = getattr(self._tvdb_client, "_api_key", None)
            if not api_key:
                return []

            return await self._tvdb_client.search(query, year=year)
        else:
            if self._tmdb_client is None:
                return []
            # Verifier si le client a une api_key valide
            api_key = getattr(self._tmdb_client, "_api_key", None)
            if not api_key:
                return []
            return await self._tmdb_client.search(query, year=year)

    async def collect_season_remap_ids(
        self, pendings: list[PendingValidation]
    ) -> dict[str, "SeasonRemap"]:
        """
        Repere les fichiers dont la numerotation est decalee par rapport au canon.

        Les teams livrent les arcs d'anime en cours numerotes S01/S02/S03 alors
        que le fournisseur les range dans une saison a numerotation continue
        (Bleach TYBW = saison 17 de BLEACH). Auto-valider ces fichiers leur
        collerait les titres d'une saison sans rapport : ils partent en
        validation manuelle avec la proposition de realignement.

        Args:
            pendings: Validations en attente du lot courant

        Returns:
            ``{id_de_pending: realignement propose}``, vide si aucun decalage
        """
        # Imports locaux : meme parser saison/episode que le chemin de
        # transfert (cf. anomaly_detector), et evite un cycle services <-> services.
        from src.adapters.cli.helpers import _extract_series_info
        from src.services import season_remap as season_remap_module
        from src.services.episode_remap import find_remap
        from src.services.season_remap import SeasonRemap

        if self._tvdb_client is None:
            return {}

        detected: dict[str, SeasonRemap] = {}
        for pending in pendings:
            if not pending.id:
                continue
            candidates = self._parse_candidates(pending.candidates)
            if not candidates or candidates[0].source != "tvdb":
                continue
            filename = pending.video_file.filename if pending.video_file else ""
            if not filename:
                continue
            # Saison redécoupée : le numéro a déjà été confirmé
            if find_remap(
                getattr(self._pending_repo, "_session", None), pending.video_file.path
            ):
                continue

            season, episode = _extract_series_info(filename)
            remap = await season_remap_module.detect_season_remap(
                self._tvdb_client,
                series_id=candidates[0].id,
                series_title=candidates[0].title,
                filename=filename,
                season=season,
                episode=episode,
            )
            if remap is not None:
                detected[pending.id] = remap

        return detected

    async def collect_excess_seasons(
        self, pendings: list[PendingValidation]
    ) -> "ExcessSeasons":
        """
        Repere les saisons ayant plus de fichiers que TVDB n'a d'episodes.

        Tous leurs fichiers partent en validation manuelle : si un episode est
        livre en deux parties, tous les numeros suivants sont decales.

        Args:
            pendings: Validations en attente du lot courant

        Returns:
            Les ids a exclure de la validation automatique et les libelles.
        """
        from src.services.anomaly_detector import AnomalyDetector, ExcessSeasons

        found = ExcessSeasons()
        if self._tvdb_client is None:
            return found
        try:
            groups = await AnomalyDetector(
                session=getattr(self._pending_repo, "_session", None),
                tvdb_client=self._tvdb_client,
                pending_repo=self._pending_repo,
            ).find_excess_episode_groups(pendings=pendings)
        except Exception as exc:
            logger.warning("Détection des saisons en excédent échouée : {}", exc)
            return found
        for group in groups:
            found.pending_ids |= group.season_pending_ids
            found.labels.append(group.summary)
        return found

    async def search_by_external_id(
        self, id_type: str, id_value: str, is_series: bool = False
    ) -> Optional[MediaDetails]:
        """
        Recherche un media par son ID externe.

        Permet de rechercher directement par ID TMDB, TVDB ou IMDB.

        Avec is_series, la fiche retournee porte toujours l'ID TMDB d'une serie :
        TMDB numerote films et series separement (245078 est un film et la serie
        « Deep »), et un ID TVDB relu comme ID TMDB designerait une autre serie.

        Args:
            id_type: Type d'ID ("tmdb", "tvdb", "imdb")
            id_value: Valeur de l'ID
            is_series: True pour n'accepter qu'une serie TMDB

        Returns:
            MediaDetails si trouve, None sinon
        """
        id_value = id_value.strip()
        expected = _EXTERNAL_ID_RES.get(id_type)
        if expected is None or not expected.fullmatch(id_value):
            return None

        if is_series:
            return await self._search_series_by_external_id(id_type, id_value)

        if id_type == "tmdb":
            if self._tmdb_client is None:
                return None
            api_key = getattr(self._tmdb_client, "_api_key", None)
            if not api_key:
                return None
            return await self._tmdb_client.get_details(id_value)

        elif id_type == "tvdb":
            if self._tvdb_client is None:
                return None
            api_key = getattr(self._tvdb_client, "_api_key", None)
            if not api_key:
                return None
            return await self._tvdb_client.get_details(id_value)

        elif id_type == "imdb":
            return await self._find_by_imdb_id(id_value)

        return None

    async def _search_series_by_external_id(
        self, id_type: str, id_value: str
    ) -> Optional[MediaDetails]:
        """Resout un ID externe en serie TMDB, None si ce n'en est pas une."""
        if not getattr(self._tmdb_client, "_api_key", None):
            return None

        if id_type == "tmdb":
            details = await self._tmdb_client.get_tv_details(id_value)
        elif id_type == "tvdb":
            details = await self._tmdb_client.find_by_external_id(id_value, "tvdb_id")
        elif id_type == "imdb":
            details = await self._find_by_imdb_id(id_value)
        else:
            return None

        return details if details is not None and details.is_tv else None

    async def _find_by_imdb_id(self, imdb_id: str) -> Optional[MediaDetails]:
        """
        Resout un ID IMDb en MediaDetails TMDB, avec relais TVDB.

        L'index inverse TMDB /find ne couvre pas tous les IDs IMDb : les arcs
        d'anime publies sur IMDb comme titres distincts (ex. tt14986406,
        *Bleach: Thousand-Year Blood War*) n'y figurent pas. TVDB les rattache
        en revanche a leur serie parente : on relaie donc IMDb -> ID de serie
        TVDB -> TMDB /find?external_source=tvdb_id, ce qui garde l'ID retourne
        dans l'espace TMDB attendu par les appelants.

        Args:
            imdb_id: ID IMDb (format ttXXXXXXX)

        Returns:
            MediaDetails si trouve, None sinon
        """
        if self._tmdb_client is None:
            return None
        if not getattr(self._tmdb_client, "_api_key", None):
            return None

        details = await self._tmdb_client.find_by_imdb_id(imdb_id)
        if details is not None:
            return details

        if self._tvdb_client is None:
            return None
        if not getattr(self._tvdb_client, "_api_key", None):
            return None

        tvdb_series_id = await self._tvdb_client.find_series_id_by_imdb_id(imdb_id)
        if tvdb_series_id is None:
            return None

        return await self._tmdb_client.find_by_external_id(tvdb_series_id, "tvdb_id")

    def list_pending(self) -> list[PendingValidation]:
        """
        Liste toutes les validations en statut 'pending'.

        Returns:
            Liste des PendingValidation avec status=PENDING
        """
        return self._pending_repo.list_pending()

    def get_pending_by_id(self, pending_id: str) -> Optional[PendingValidation]:
        """
        Recupere une validation en attente par son ID.

        Args:
            pending_id: ID de la validation a recuperer

        Returns:
            PendingValidation si trouve, None sinon
        """
        return self._pending_repo.get_by_id(pending_id)

    def list_auto_validated(self) -> list[PendingValidation]:
        """
        Liste les fichiers auto-valides (candidats a la re-association).

        Returns:
            Liste des PendingValidation avec auto_validated=True et status=VALIDATED
        """
        return self._pending_repo.list_auto_validated()

    def list_validated(self) -> list[PendingValidation]:
        """
        Liste toutes les validations avec statut 'validated'.

        Returns:
            Liste des PendingValidation avec status=VALIDATED
        """
        return self._list_by_status(ValidationStatus.VALIDATED)

    def _list_by_status(self, status: ValidationStatus) -> list[PendingValidation]:
        """
        Liste les validations par statut.

        Methode interne utilisant le repository avec filtrage Python.
        Note: Pourrait etre optimise avec une methode repository dediee.

        Args:
            status: Statut a filtrer

        Returns:
            Liste des PendingValidation avec le statut demande
        """
        # Acces direct a la session du repository pour une requete custom
        # C'est un compromis acceptable en attendant une methode repository
        from sqlmodel import select

        from src.infrastructure.persistence.models import PendingValidationModel

        statement = select(PendingValidationModel).where(
            PendingValidationModel.validation_status == status.value
        )
        models = self._pending_repo._session.exec(statement).all()
        return [self._pending_repo._to_entity(model) for model in models]
