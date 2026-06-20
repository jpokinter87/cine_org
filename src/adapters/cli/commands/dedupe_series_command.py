"""Commande CLI dedupe-series : consolidation des séries éclatées (zone video).

Détecte les séries présentes sur plusieurs dossiers de symlinks (`Titre (Année)`
+ dossier sans année / annexe) et les consolide dans le dossier portant l'année :
les symlinks de l'autre dossier y sont reversés (année ajoutée au titre), les
doublons dédupliqués, et `symlink_path` mis à jour en base. Le **storage n'est
jamais modifié** (il peut être éclaté sans conséquence). Dry-run par défaut.
"""

from pathlib import Path
from typing import Annotated

import typer
from rich.table import Table

from src.adapters.cli.validation import console
from src.container import Container
from src.services.series_dedup import DedupPlan, SeriesDeduplicator

_ACTIONABLE = ("PARTIAL_FLAG", "CLEAN")


def dedupe_series(
    apply: Annotated[
        bool,
        typer.Option("--apply", help="Exécuter (défaut : dry-run, rapport seul)"),
    ] = False,
) -> None:
    """Consolide les séries éclatées sur plusieurs dossiers de symlinks (zone video).

    Sans --apply : affiche le plan (rien n'est modifié).
    Avec --apply : reverse les symlinks dans le dossier « Titre (Année) », met à
    jour la base, supprime les dossiers vidés, et écrit un manifeste. Le storage
    n'est jamais touché.
    """
    from loguru import logger as loguru_logger

    container = Container()
    config = container.config()
    container.database.init()

    dedup = SeriesDeduplicator(
        storage_dir=Path(config.storage_dir),
        video_dir=Path(config.video_dir),
        sandbox_dir=config.resolved_sandbox_dir,
    )

    loguru_logger.disable("src")
    try:
        with console.status("[cyan]Analyse de la zone video..."):
            plan = dedup.build_plan()
        actionable = _display_plan(plan)
        if not actionable:
            console.print("\n[green]Aucune série éclatée à consolider.[/green]")
            return

        session = container.session()
        try:
            res = dedup.execute(plan, session, dry_run=not apply)
        finally:
            session.close()

        if not apply:
            console.print(
                f"\n[bold]Dry-run :[/bold] {res.moved} symlink(s) à reverser, "
                f"{res.deduped} doublon(s) à dédupliquer, {res.db_updated} MAJ DB."
            )
            console.print("[dim]Pour exécuter : cineorg dedupe-series --apply[/dim]")
        else:
            console.print(
                f"\n[bold green]Terminé.[/bold green] "
                f"{res.moved} symlink(s) reversé(s), {res.deduped} dédupliqué(s), "
                f"{res.db_updated} MAJ DB."
            )
            if res.manifest_path:
                console.print(f"[dim]Manifeste : {res.manifest_path}[/dim]")
        if res.errors:
            console.print(f"\n[yellow]{len(res.errors)} avertissement(s) :[/yellow]")
            for e in res.errors[:10]:
                console.print(f"  [yellow]• {e}[/yellow]")
    finally:
        loguru_logger.enable("src")


def _display_plan(plan: DedupPlan) -> bool:
    """Affiche les groupes à consolider. Renvoie True s'il y a quelque chose à faire."""
    groups = [
        d
        for d in plan.video
        if d.status in _ACTIONABLE and d.keeper and d.keeper.year
    ]
    if groups:
        table = Table(title="À consolider — VIDEO", title_justify="left")
        table.add_column("Série")
        table.add_column("Dossier conservé (année)")
        table.add_column("Sources (reversées)")
        table.add_column("Épisodes", justify="right")
        for d in sorted(groups, key=lambda x: x.title):
            sources = [*d.removable, *d.flagged]
            to_move = sum(s.n_videos for s in sources)
            table.add_row(
                d.title,
                d.keeper.path.name,
                ", ".join(s.path.name or "(racine)" for s in sources),
                str(to_move),
            )
        console.print(table)

    skipped = [d for d in plan.video if d.status.startswith("SKIP")]
    if skipped:
        console.print(
            f"[dim]{len(skipped)} groupe(s) ignoré(s) (remakes / sans ancre d'année, "
            "non touchés) : " + ", ".join(sorted({d.title for d in skipped})) + "[/dim]"
        )
    return bool(groups)
