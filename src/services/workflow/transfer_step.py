"""
Etape de transfert du workflow : construction du batch, dry-run et execution.
"""

from loguru import logger

from .dataclasses import WorkflowConfig, WorkflowState


class TransferStepMixin:
    """Mixin pour l'etape de transfert et resume."""

    async def _batch_transfer(
        self, config: WorkflowConfig, state: WorkflowState
    ) -> None:
        """
        Construit et exécute le batch de transferts.

        En mode dry-run: affiche l'arborescence
        En mode normal: exécute les transferts après confirmation
        """
        from src.adapters.cli.batch_builder import build_transfers_batch

        validated_list = self._validation_service.list_validated()

        # Filtrer pour ne traiter que les fichiers de cette session
        if state.created_pending_ids:
            session_validated = [
                v for v in validated_list if v.id in state.created_pending_ids
            ]
        else:
            session_validated = [
                v
                for v in validated_list
                if v.video_file and v.video_file.id in state.created_video_file_ids
            ]

        if not session_validated:
            return

        # Construire les transferts (sans persister Movie/Series/Episode en dry-run)
        transfers = await build_transfers_batch(
            session_validated,
            self._container,
            config.storage_dir,
            config.video_dir,
            dry_run=config.dry_run,
        )
        state.transfers = transfers

        if config.dry_run:
            await self._display_dry_run(config, state)
        else:
            await self._execute_transfers(config, state)

    async def _display_dry_run(
        self, config: WorkflowConfig, state: WorkflowState
    ) -> None:
        """Affiche le résultat en mode dry-run."""
        from src.adapters.cli.helpers import _display_transfer_tree

        self._console.print(
            "\n[yellow]Mode dry-run - aucun transfert effectué[/yellow]"
        )
        self._console.print(
            f"[dim]{len(state.transfers)} fichier(s) seraient transférés[/dim]\n"
        )

        if state.transfers:
            _display_transfer_tree(
                state.transfers, config.storage_dir, config.video_dir
            )

    async def _execute_transfers(
        self, config: WorkflowConfig, state: WorkflowState
    ) -> None:
        """Exécute les transferts après confirmation."""
        from src.adapters.cli.validation import (
            display_batch_summary,
            execute_batch_transfer,
        )
        from rich.prompt import Confirm

        self._console.print("\n[bold cyan]Transfert des fichiers valides[/bold cyan]\n")

        display_batch_summary(state.transfers)

        if not Confirm.ask("\n[bold]Exécuter le transfert ?[/bold]", default=False):
            self._console.print("[yellow]Transfert annulé.[/yellow]")
            return

        results = await execute_batch_transfer(state.transfers, self._transferer)
        success_count = sum(1 for r in results if r.get("success", False))

        # Mettre a jour file_path sur les entites apres transfert reussi
        self._update_file_paths(state.transfers, results)

        # Recalcul de la complétude des séries touchées : verdict à jour après
        # transfert (sinon une série complétée reste affichée « incomplète »).
        series_ids = {
            t.get("series_id")
            for t, r in zip(state.transfers, results)
            if r.get("success") and t.get("series_id")
        }
        if series_ids:
            from src.services.completeness.recompute import (
                recompute_completeness_for_series,
            )

            session = self._container.session()
            try:
                await recompute_completeness_for_series(
                    session, self._container.tvdb_client(), series_ids
                )
            except Exception as e:
                logger.warning(f"Recalcul complétude post-transfert échoué : {e}")
            finally:
                session.close()

        # Log de transfert pour traçabilité
        self._write_transfer_log(state.transfers, results, config.storage_dir)

        self._console.print(
            f"\n[bold green]{success_count}[/bold green] fichier(s) transféré(s)"
        )

    def _update_file_paths(self, transfers: list[dict], results: list[dict]) -> None:
        """Met a jour file_path et symlink_path sur Movie/Episode apres transfert reussi."""
        from sqlmodel import select

        from src.infrastructure.persistence.models import (
            EpisodeModel,
            MovieModel,
            MoviePartModel,
        )

        session = self._container.session()
        updated = 0
        try:
            for transfer, result in zip(transfers, results):
                if not result.get("success"):
                    continue

                storage_path = transfer.get("destination")
                symlink_path = transfer.get("symlink_destination")
                if not storage_path:
                    continue

                storage_str = str(storage_path)
                symlink_str = str(symlink_path) if symlink_path else None

                movie_id = transfer.get("movie_id")
                part_number = transfer.get("movie_part_number")
                if movie_id and part_number is not None:
                    # Partie non primaire : enregistrer une MoviePart, ne pas
                    # ecraser le file_path de la fiche (porte par la Partie 1).
                    existing_part = session.exec(
                        select(MoviePartModel).where(
                            MoviePartModel.movie_id == int(movie_id),
                            MoviePartModel.part_number == int(part_number),
                        )
                    ).first()
                    if existing_part:
                        existing_part.file_path = storage_str
                        existing_part.symlink_path = symlink_str
                        session.add(existing_part)
                    else:
                        session.add(
                            MoviePartModel(
                                movie_id=int(movie_id),
                                part_number=int(part_number),
                                file_path=storage_str,
                                symlink_path=symlink_str,
                            )
                        )
                    updated += 1
                elif movie_id:
                    movie = session.get(MovieModel, int(movie_id))
                    if movie:
                        movie.file_path = storage_str
                        movie.symlink_path = symlink_str
                        session.add(movie)
                        updated += 1

                episode_id = transfer.get("episode_id")
                if episode_id:
                    ep = session.get(EpisodeModel, int(episode_id))
                    if ep:
                        ep.file_path = storage_str
                        ep.symlink_path = symlink_str
                        session.add(ep)
                        updated += 1

            if updated:
                session.commit()
        finally:
            session.close()

    def _write_transfer_log(
        self, transfers: list[dict], results: list[dict], storage_dir: object
    ) -> None:
        """Écrit un log JSON des transferts effectués."""
        import json
        from datetime import datetime
        from pathlib import Path

        details = []
        for transfer, result in zip(transfers, results):
            if result.get("success"):
                details.append(
                    {
                        "name": transfer.get("new_filename", ""),
                        "storage": str(transfer.get("destination", "")),
                        "symlink": str(transfer.get("symlink_destination", "")),
                    }
                )
        if not details:
            return

        log_dir = Path(storage_dir) / ".transfer_logs"
        log_dir.mkdir(exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_file = log_dir / f"transfer_{timestamp}.json"
        log_data = {
            "timestamp": datetime.now().isoformat(),
            "count": len(details),
            "files": details,
        }
        try:
            log_file.write_text(json.dumps(log_data, ensure_ascii=False, indent=2))
            self._console.print(f"[dim]Log de transfert : {log_file}[/dim]")
        except Exception as e:
            self._console.print(f"[dim]Log de transfert impossible : {e}[/dim]")

    def _print_summary(self, state: WorkflowState) -> None:
        """Affiche le résumé final du workflow."""
        self._console.print("\n[bold]Résumé:[/bold]")
        self._console.print(f"  Scannés: {len(state.scan_results)}")
        self._console.print(f"  Auto-validés: {state.auto_validated_count}")

        if state.manual_validated_count > 0:
            self._console.print(
                f"  Validés manuellement: {state.manual_validated_count}"
            )

        validated_total = state.auto_validated_count + state.manual_validated_count
        if validated_total > 0:
            self._console.print(f"  Total validés: {validated_total}")

    async def _cleanup_dry_run(self, state: WorkflowState) -> None:
        """
        Nettoie les données temporaires créées pendant le dry-run.

        Ne supprime que les PendingValidation et VideoFile créés par ce dry-run
        sans jamais toucher aux validations en cours dans la file Web ni violer
        les contraintes FK.
        """
        if not state.created_video_file_ids and not state.created_pending_ids:
            return

        from sqlmodel import select

        from src.infrastructure.persistence.models import PendingValidationModel

        pending_repo = self._container.pending_validation_repository()
        video_file_repo = self._container.video_file_repository()
        cleaned = 0

        # 1. Supprimer d'abord les PendingValidation créées par ce dry-run
        if state.created_pending_ids:
            for pv_id in state.created_pending_ids:
                if pending_repo.delete(pv_id):
                    cleaned += 1
        else:
            # Fallback si seuls created_video_file_ids ont été renseignés :
            # si plusieurs PendingValidation pointent vers le même VideoFile
            # (ex. une validation web préexistante + celle du dry-run), ne
            # supprimer que la plus récente (id max) et préserver la file web.
            repo_session = getattr(pending_repo, "_session", None)
            for vf_id in state.created_video_file_ids:
                if repo_session is not None:
                    rows = list(
                        repo_session.exec(
                            select(PendingValidationModel)
                            .where(PendingValidationModel.video_file_id == int(vf_id))
                            .order_by(PendingValidationModel.id)
                        ).all()
                    )
                    if rows:
                        target_id = str(rows[-1].id)
                        if pending_repo.delete(target_id):
                            cleaned += 1
                else:
                    pv = pending_repo.get_by_video_file_id(vf_id)
                    if pv and pv.id:
                        if pending_repo.delete(pv.id):
                            cleaned += 1

        # 2. Ne supprimer un VideoFile que s'il n'est plus référencé par aucune
        #    PendingValidation (évite IntegrityError FK et protège la file web).
        for vf_id in state.created_video_file_ids:
            still_referenced = pending_repo.get_by_video_file_id(vf_id) is not None
            if not still_referenced:
                video_file_repo.delete(vf_id)

        self._console.print(
            f"\n[dim]Dry-run: {cleaned} enregistrement(s) "
            f"temporaire(s) nettoyé(s)[/dim]"
        )
