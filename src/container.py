"""
Container d'injection de dependances via dependency-injector.

Fournit une gestion centralisee des dependances pour les interfaces CLI et Web.
Inclut les repositories SQLModel et les services de persistance.
"""

from dependency_injector import containers, providers

from .adapters.api.cache import APICache
from .adapters.api.jellyfin_client import JellyfinClient
from .adapters.api.tmdb_client import TMDBClient
from .adapters.api.tvdb_client import TVDBClient
from .adapters.funnel import FunnelController
from .adapters.file_system import FileSystemAdapter
from .adapters.parsing.guessit_parser import GuessitFilenameParser
from .adapters.parsing.mediainfo_extractor import MediaInfoExtractor
from .adapters.torrent.deluge_client import build_torrent_client
from .config import Settings
from .infrastructure.persistence.database import init_db, get_session
from .infrastructure.persistence.repositories import (
    SQLModelMovieRepository,
    SQLModelSeriesRepository,
    SQLModelEpisodeRepository,
    SQLModelVideoFileRepository,
    SQLModelPendingValidationRepository,
    SQLModelTrashRepository,
)
from .infrastructure.persistence.hash_service import compute_file_hash
from .services.enricher import EnricherService
from .services.hardlink_service import HardlinkService
from .services.sandbox_service import SandboxService
from .services.importer import ImporterService
from .services.cleanup import CleanupService
from .services.integrity import IntegrityChecker
from .services.repair import RepairService
from .services.matcher import MatcherService
from .services.download_guard import DownloadGuard
from .services.episode_remap import load_merged_part_paths
from .services.scanner import ScannerService
from .services.renamer import RenamerService
from .services.organizer import OrganizerService
from .services.quality_scorer import QualityScorerService
from .services.transferer import TransfererService
from .services.validation import ValidationService
from .services.share.share_service import ShareService
from .services.workflow import WorkflowService


class Container(containers.DeclarativeContainer):
    """Container DI de l'application.

    Fournit l'injection de dependances pour les interfaces CLI et Web.
    Inclut les repositories SQLModel pour la persistance.

    Utilisation :
        container = Container()
        container.database.init()  # Initialise la DB une fois
        scanner = container.scanner_service()
        movie_repo = container.movie_repository()
    """

    # Le wiring est fait explicitement dans main.py pour eviter les problemes d'import
    # Modules a wirer :
    # - src.main (point d'entree CLI)
    # - src.adapters.cli.commands (ajoute plus tard)
    # - src.adapters.web.routes.* (ajoute plus tard)

    # Configuration - singleton charge une seule fois
    config = providers.Singleton(Settings)

    # Database - Resource pour initialisation unique
    database = providers.Resource(init_db)

    # Session factory - nouvelle session a chaque appel
    session = providers.Factory(lambda: next(get_session()))

    # Adapters - implementations concretes des ports
    file_system = providers.Singleton(FileSystemAdapter)
    filename_parser = providers.Singleton(GuessitFilenameParser)
    media_info_extractor = providers.Singleton(MediaInfoExtractor)

    # Client BitTorrent (Deluge) : None si CINEORG_DELUGE_* non renseignés
    torrent_client = providers.Factory(build_torrent_client, settings=config)

    # Services
    # Un scanner (donc un garde-fou, donc une requête Deluge) par scan
    scanner_service = providers.Factory(
        ScannerService,
        file_system=file_system,
        filename_parser=filename_parser,
        media_info_extractor=media_info_extractor,
        settings=config,
        download_guard=providers.Factory(DownloadGuard, torrent_client=torrent_client),
        ignored_paths=providers.Object(load_merged_part_paths),
    )

    # Repositories - Factory pour nouvelle instance avec session fraiche
    movie_repository = providers.Factory(
        SQLModelMovieRepository,
        session=session,
    )
    series_repository = providers.Factory(
        SQLModelSeriesRepository,
        session=session,
    )
    episode_repository = providers.Factory(
        SQLModelEpisodeRepository,
        session=session,
    )
    video_file_repository = providers.Factory(
        SQLModelVideoFileRepository,
        session=session,
    )
    pending_validation_repository = providers.Factory(
        SQLModelPendingValidationRepository,
        session=session,
    )
    trash_repository = providers.Factory(
        SQLModelTrashRepository,
        session=session,
    )

    # Services de renommage et organisation (stateless - Singletons)
    renamer_service = providers.Singleton(RenamerService)
    organizer_service = providers.Singleton(OrganizerService)
    quality_scorer_service = providers.Singleton(QualityScorerService)

    # Service de transfert - Factory car depend des paths de configuration
    # Note: storage_dir et video_dir sont injectes via config.paths_storage/paths_video
    # Utiliser: container.transferer_service(storage_dir=Path(...), video_dir=Path(...))
    transferer_service = providers.Factory(
        TransfererService,
        file_system=file_system,
        symlink_manager=file_system,  # FileSystemAdapter implemente les deux interfaces
    )

    # Cache API - Singleton pour partage entre clients
    api_cache = providers.Singleton(
        APICache,
        cache_dir=".cache/api",
    )

    # Clients API - Singleton avec api_key depuis config
    # Si api_key est None/vide, le client sera cree mais ValidationService
    # gere ce cas en verifiant client._api_key avant utilisation
    tmdb_client = providers.Singleton(
        TMDBClient,
        api_key=config.provided.tmdb_api_key,
        cache=api_cache,
    )

    tvdb_client = providers.Singleton(
        TVDBClient,
        api_key=config.provided.tvdb_api_key,
        cache=api_cache,
    )

    # Service de scoring (stateless - Singleton)
    matcher_service = providers.Singleton(MatcherService)

    # Service de validation - Factory car depend de repositories (sessions fraiches)
    validation_service = providers.Factory(
        ValidationService,
        pending_repo=pending_validation_repository,
        matcher=matcher_service,
        tmdb_client=tmdb_client,
        tvdb_client=tvdb_client,
    )

    # Service d'import de videotheque - Factory car depend de repositories
    # Utiliser: container.importer_service(dry_run=True/False)
    importer_service = providers.Factory(
        ImporterService,
        file_system=file_system,
        filename_parser=filename_parser,
        media_info_extractor=media_info_extractor,
        video_file_repo=video_file_repository,
        pending_repo=pending_validation_repository,
        compute_hash_fn=compute_file_hash,
    )

    # Service d'enrichissement - Factory car depend de repositories (sessions fraiches)
    enricher_service = providers.Factory(
        EnricherService,
        pending_repo=pending_validation_repository,
        video_file_repo=video_file_repository,
        matcher=matcher_service,
        tmdb_client=tmdb_client,
        tvdb_client=tvdb_client,
    )

    # Service de verification d'integrite - Factory
    # Note: storage_dir et video_dir doivent etre passes explicitement
    integrity_checker = providers.Factory(
        IntegrityChecker,
        file_system=file_system,
        video_file_repo=video_file_repository,
    )

    # Service de reparation - Factory
    # Note: storage_dir, video_dir et trash_dir doivent etre passes explicitement
    repair_service = providers.Factory(
        RepairService,
        file_system=file_system,
        video_file_repo=video_file_repository,
    )

    # Service de cleanup - Factory
    # Note: repair_service doit etre passe explicitement (necessite storage_dir/video_dir)
    cleanup_service = providers.Factory(
        CleanupService,
        organizer_service=organizer_service,
        video_file_repo=video_file_repository,
        movie_repo=movie_repository,
        series_repo=series_repository,
        episode_repo=episode_repository,
    )

    # Service de sandbox - Factory car dépend des paths de configuration
    # Note: sandbox_dir, storage_dir, downloads_dir passés via config
    sandbox_service = providers.Factory(SandboxService)

    # Service de hardlinks seeding - purge et rotation
    hardlink_service = providers.Factory(
        HardlinkService, settings=config, torrent_client=torrent_client
    )

    # Service de workflow - Factory pour nouvelle instance a chaque execution
    # Orchestre le workflow complet de traitement des videos
    workflow_service = providers.Factory(WorkflowService)

    # Partage éphémère SP3b — client Jellyfin, contrôleur Funnel, service de partage
    jellyfin_client = providers.Singleton(
        JellyfinClient,
        base_url=config.provided.jellyfin_url,
        api_key=config.provided.jellyfin_api_key,
    )

    funnel_controller = providers.Singleton(FunnelController)

    share_service = providers.Factory(
        ShareService,
        session=session,
        partage_dir=config.provided.jellyfin_partage_dir,
        jellyfin_client=jellyfin_client,
        funnel=funnel_controller,
    )
