# Scan incrémental de l'écran Import — plan

Spec : `docs/superpowers/specs/2026-12-14-scan-incremental-web-design.md`
Worktree : `../cine_org-scan-incremental`, branche `feat/scan-incremental` (depuis master c0ea94c).

1. Tests (rouges) dans `tests/unit/web/test_scan_incremental.py` : conservé, retiré,
   ignoré réanalysé, auto-validation des seuls nouveaux, compteurs `scanned`/`removed`.
   → vérifier : ils échouent.
2. `src/web/routes/workflow.py` : remplacer l'étape « Réinitialisation » par une
   réconciliation après le scan (fonction pure `_split_queue(pendings, scan_results,
   prune)` → (à retirer, nouveaux résultats)) ; matching des seuls nouveaux ;
   auto-validation des seuls nouveaux ; `progress.removed`, `progress.kept`.
   → vérifier : tests verts.
3. `import/_sidebar.html` : retirer la confirmation ; libellé « N nouveau(x) · M retiré(s) ».
   Adapter `test_import_scan.py` si besoin. → vérifier : tests web verts.
4. README (section Import : avertissement Rescanner → comportement incrémental ;
   Dépannage « Mes choix ont disparu » à réécrire). Suite complète, ruff ciblé.
5. Commit, `uv run cz bump --yes`, push branche + tag, PR (sans fusion).
