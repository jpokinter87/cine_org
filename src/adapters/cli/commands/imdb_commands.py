"""
Commandes CLI pour la gestion des datasets IMDb (import, sync, stats, migrate-cache).
"""

import asyncio
from pathlib import Path
from typing import Annotated

import typer
from sqlmodel import Session, select

from src.adapters.cli.helpers import suppress_loguru, with_container
from src.adapters.cli.validation import console


def _sync_imdb_for_model(
    session: Session,
    model_class,
    importer,
    limit: int,
) -> tuple[int, int]:
    """
    Synchronise les notes IMDb depuis le cache local pour un type d'entite.

    Itere sur les enregistrements ayant un imdb_id mais pas encore d'imdb_rating
    et applique la note (et le nombre de votes) trouvee dans le cache local.

    Args:
        session: Session SQLModel active
        model_class: MovieModel ou SeriesModel
        importer: IMDbDatasetImporter (ou tout objet exposant get_rating(imdb_id))
        limit: Nombre maximum d'entites a traiter

    Returns:
        Tuple (synced, not_found) — nombre d'entites mises a jour et manquees.
    """
    statement = (
        select(model_class)
        .where(model_class.imdb_id.is_not(None))
        .where(model_class.imdb_rating.is_(None))
        .limit(limit)
    )
    rows = session.exec(statement).all()

    synced = 0
    not_found = 0
    for row in rows:
        rating = importer.get_rating(row.imdb_id)
        if rating:
            row.imdb_rating = rating[0]
            row.imdb_votes = rating[1]
            session.add(row)
            synced += 1
        else:
            not_found += 1

    session.commit()
    return synced, not_found


# Application Typer pour les commandes IMDb
imdb_app = typer.Typer(
    name="imdb",
    help="Commandes de gestion des datasets IMDb",
    rich_markup_mode="rich",
)


@imdb_app.command("import")
def imdb_import(
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help="Force le re-telechargement meme si le fichier est recent",
        ),
    ] = False,
    akas: Annotated[
        bool,
        typer.Option(
            "--akas",
            "-a",
            help="Importe aussi les titres alternatifs FR/EN (title.akas.tsv.gz)",
        ),
    ] = False,
) -> None:
    """Telecharge et importe les datasets IMDb dans le cache dédié imdb_cache.db."""
    asyncio.run(_imdb_import_async(force, akas))


@with_container()
async def _imdb_import_async(container, force: bool, akas: bool = False) -> None:
    """Implementation async de la commande imdb import."""
    from rich.status import Status

    from src.adapters.imdb.dataset_importer import IMDbDatasetImporter
    from src.infrastructure.persistence.database import imdb_session_scope, init_imdb_db

    cache_dir = Path(".cache/imdb")
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_db = init_imdb_db()

    with imdb_session_scope(cache_db) as session:
        importer = IMDbDatasetImporter(cache_dir=cache_dir, session=session)

        with suppress_loguru():
            ratings_file = cache_dir / "title.ratings.tsv.gz"

            if force or importer.needs_update(ratings_file, max_age_days=7):
                with Status(
                    "[cyan]Telechargement du dataset title.ratings...", console=console
                ):
                    ratings_file = await importer.download_dataset("title.ratings")
                console.print("[green]Telechargement termine.[/green]")
            else:
                console.print(
                    "[yellow]Dataset recent, pas de telechargement necessaire.[/yellow]"
                )
                console.print(
                    "[dim]Utilisez --force pour forcer le re-telechargement.[/dim]"
                )

            with Status("[cyan]Import des notes en base...", console=console):
                stats = importer.import_ratings(ratings_file)

            console.print("\n[bold]Resume de l'import (notes):[/bold]")
            console.print(f"  [green]{stats.imported:,}[/green] notes importees")
            if stats.errors > 0:
                console.print(f"  [red]{stats.errors:,}[/red] erreurs")

            if akas:
                akas_file = cache_dir / "title.akas.tsv.gz"
                if force or importer.needs_update(akas_file, max_age_days=30):
                    with Status(
                        "[cyan]Telechargement du dataset title.akas...", console=console
                    ):
                        akas_file = await importer.download_dataset("title.akas")
                    console.print("[green]Telechargement akas termine.[/green]")
                with Status(
                    "[cyan]Import des titres alternatifs FR/EN...", console=console
                ):
                    akas_stats = importer.import_akas(akas_file)
                console.print("\n[bold]Resume de l'import (akas FR/EN):[/bold]")
                console.print(
                    f"  [green]{akas_stats.imported:,}[/green] titres importes "
                    f"([dim]{akas_stats.skipped:,} ignores[/dim])"
                )


@imdb_app.command("sync")
def imdb_sync(
    limit: Annotated[
        int,
        typer.Option(
            "--limit",
            "-l",
            help="Nombre maximum d'entites a synchroniser (par cible)",
        ),
    ] = 100,
    target: Annotated[
        str,
        typer.Option(
            "--target",
            "-t",
            help="Cible de la synchronisation : movies, series ou all (defaut)",
        ),
    ] = "all",
) -> None:
    """Synchronise les notes IMDb avec les films et/ou series en base."""
    asyncio.run(_imdb_sync_async(limit, target))


@with_container()
async def _imdb_sync_async(container, limit: int, target: str) -> None:
    """Implementation async de la commande imdb sync."""
    from loguru import logger as loguru_logger

    from src.adapters.imdb.dataset_importer import IMDbDatasetImporter
    from src.infrastructure.persistence.database import (
        imdb_session_scope,
        session_scope,
    )
    from src.infrastructure.persistence.models import MovieModel, SeriesModel

    target = target.lower().strip()
    if target not in {"movies", "series", "all"}:
        console.print(f"[red]Cible invalide:[/red] {target!r} (movies, series ou all)")
        return

    cache_dir = Path(".cache/imdb")
    cache_path = container.config().imdb_cache_path

    loguru_logger.disable("src")

    try:
        with session_scope() as main_session:
            if cache_path.exists():
                ctx = imdb_session_scope(cache_path)
            else:
                ctx = session_scope()
            with ctx as imdb_session:
                importer = IMDbDatasetImporter(
                    cache_dir=cache_dir, session=imdb_session
                )
                targets = []
                if target in {"movies", "all"}:
                    targets.append((MovieModel, "film"))
                if target in {"series", "all"}:
                    targets.append((SeriesModel, "serie"))

                any_synced = False
                for model_class, label in targets:
                    console.print(
                        f"[bold cyan]Synchronisation IMDb {label}s[/bold cyan]\n"
                    )
                    synced, not_found = _sync_imdb_for_model(
                        session=main_session,
                        model_class=model_class,
                        importer=importer,
                        limit=limit,
                    )
                    if synced == 0 and not_found == 0:
                        console.print(f"  [dim]Aucune {label} a synchroniser.[/dim]\n")
                        continue

                    any_synced = any_synced or synced > 0
                    console.print(
                        f"  [green]{synced}[/green] {label}(s) synchronise(s)"
                    )
                    if not_found > 0:
                        console.print(
                            f"  [yellow]{not_found}[/yellow] non trouve(s) dans le cache IMDb"
                        )
                    console.print()

                if not any_synced and target == "all":
                    console.print(
                        "[dim]Tous les imdb_id de la base ont deja une note locale.[/dim]"
                    )

    finally:
        loguru_logger.enable("src")


@imdb_app.command("stats")
def imdb_stats() -> None:
    """Affiche les statistiques du cache IMDb local."""
    asyncio.run(_imdb_stats_async())


@with_container()
async def _imdb_stats_async(container) -> None:
    """Implementation async de la commande imdb stats."""
    from src.adapters.imdb.dataset_importer import IMDbDatasetImporter
    from src.infrastructure.persistence.database import (
        imdb_session_scope,
        session_scope,
    )

    cache_dir = Path(".cache/imdb")
    cache_path = container.config().imdb_cache_path
    if cache_path.exists():
        with imdb_session_scope(cache_path) as session:
            stats = IMDbDatasetImporter(
                cache_dir=cache_dir, session=session
            ).get_stats()
        source_label = str(cache_path)
    else:
        with session_scope() as session:
            stats = IMDbDatasetImporter(
                cache_dir=cache_dir, session=session
            ).get_stats()
        source_label = "cineorg.db (non migré)"

    console.print(
        f"[bold cyan]Statistiques du cache IMDb[/bold cyan] ({source_label})\n"
    )
    console.print(f"  Notes (imdb_ratings): [bold]{stats['ratings_count']:,}[/bold]")
    console.print(
        f"  Titres alternatifs (imdb_akas): [bold]{stats['akas_count']:,}[/bold]"
    )
    if stats["last_updated"]:
        console.print(f"  Derniere mise a jour: [bold]{stats['last_updated']}[/bold]")
    else:
        console.print("  [yellow]Aucune donnee importee.[/yellow]")
        console.print(
            "  [dim]Utilisez 'cineorg imdb import' pour importer les notes.[/dim]"
        )


@imdb_app.command("migrate-cache")
def imdb_migrate_cache(
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Simule la migration et affiche les volumes sans modifier les bases",
        ),
    ] = False,
    keep_source: Annotated[
        bool,
        typer.Option(
            "--keep-source",
            help="Conserve les tables IMDb dans cineorg.db après copie vers imdb_cache.db",
        ),
    ] = False,
) -> None:
    """Déplace imdb_ratings et imdb_akas (filtrée FR/EN) hors de cineorg.db vers imdb_cache.db."""
    from src.adapters.imdb.dataset_importer import migrate_imdb_cache
    from src.config import Settings

    settings = Settings()
    db_url = settings.database_url
    if not db_url.startswith("sqlite:///"):
        console.print("[red]Migration réservée aux bases SQLite fichier.[/red]")
        raise typer.Exit(code=1)

    main_db = Path(db_url.replace("sqlite:///", ""))
    cache_db = settings.imdb_cache_path

    if not main_db.exists():
        console.print(f"[red]Base principale introuvable : {main_db}[/red]")
        raise typer.Exit(code=1)

    mode = "Simulation (dry-run)" if dry_run else "Migration vers imdb_cache.db"
    console.print(f"[bold cyan]{mode}[/bold cyan]")
    console.print(f"  Source : {main_db}")
    console.print(f"  Cible  : {cache_db}\n")

    report = migrate_imdb_cache(
        main_db, cache_db, dry_run=dry_run, keep_source=keep_source
    )

    def _fmt_mb(size: int) -> str:
        return f"{size / (1024 * 1024):.1f} Mo"

    console.print(f"  Notes à migrer : [bold]{report.ratings_migrated:,}[/bold]")
    console.print(
        f"  Akas FR/EN conservés : [bold]{report.akas_migrated:,}[/bold] "
        f"(sur {report.akas_total_source:,} dans la source)"
    )
    if not dry_run:
        console.print(
            f"  Taille cineorg.db : {_fmt_mb(report.main_size_before)} → "
            f"[green]{_fmt_mb(report.main_size_after)}[/green]"
        )
        console.print(
            f"  Taille imdb_cache.db : [bold]{_fmt_mb(report.cache_size)}[/bold]"
        )
        if report.dropped_from_main:
            console.print(
                "  [green]Tables IMDb supprimées de cineorg.db et VACUUM exécuté.[/green]"
            )
