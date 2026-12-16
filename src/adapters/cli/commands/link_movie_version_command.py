"""Commande CLI link-movie-version : rattache un fichier comme version d'un film.

Le fichier (symlink de la zone video) devient une version supplémentaire de la
fiche ; la meilleure qualité devient la version par défaut. Simulation par
défaut ; --apply pour écrire. Le storage n'est jamais modifié.
"""

from pathlib import Path
from typing import Annotated

import typer

from src.adapters.cli.validation import console
from src.container import Container
from src.infrastructure.persistence.models import MovieModel
from src.services.movie_versions import attach_version, ensure_best_primary


def link_movie_version(
    movie_id: Annotated[int, typer.Argument(help="Identifiant de la fiche film")],
    symlink: Annotated[
        Path, typer.Argument(help="Symlink de la version, dans la zone video")
    ],
    apply: Annotated[
        bool,
        typer.Option("--apply", help="Exécuter (défaut : simulation, rapport seul)"),
    ] = False,
) -> None:
    """Rattache un fichier comme version supplémentaire d'un film.

    Sans --apply : affiche ce qui serait fait (rien n'est écrit).
    Avec --apply : crée la version, puis fait de la meilleure qualité la
    version par défaut.
    """
    from loguru import logger as loguru_logger

    container = Container()
    container.database.init()
    loguru_logger.disable("src")

    if not symlink.is_symlink() or not symlink.exists():
        console.print(f"[red]Symlink absent ou cassé : {symlink}[/red]")
        raise typer.Exit(code=1)
    storage = symlink.resolve()

    session = container.session()
    try:
        movie = session.get(MovieModel, movie_id)
        if movie is None:
            console.print(f"[red]Film #{movie_id} introuvable.[/red]")
            raise typer.Exit(code=1)

        console.print(f"Film #{movie_id} : [bold]{movie.title}[/bold] ({movie.year})")
        console.print(f"  version par défaut : {Path(movie.file_path or '').name}")
        console.print(f"  version ajoutée    : {storage.name}")

        if not apply:
            console.print("\n[bold]Simulation :[/bold] rien n'a été écrit.")
            console.print(
                "[dim]Pour exécuter : cineorg link-movie-version "
                f'{movie_id} "{symlink}" --apply[/dim]'
            )
            return

        try:
            attach_version(session, movie_id, storage, symlink)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc
        ensure_best_primary(session, movie_id)
        session.refresh(movie)
        console.print(
            f"\n[green]Version rattachée.[/green] Par défaut : "
            f"{Path(movie.file_path or '').name}"
        )
    finally:
        session.close()
