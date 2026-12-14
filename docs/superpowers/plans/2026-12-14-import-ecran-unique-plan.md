# Plan — Import en un écran, étape B (écran unique)

Spec : `docs/superpowers/specs/2026-12-14-import-ecran-unique-design.md`
Branche : `feat/import-ecran-unique` · worktree `/home/jp/PythonProject/cine_org-import-un-ecran`
Une seule PR. TDD : chaque étape commence par ses tests (`tests/unit/web/test_import_*.py`,
client FastAPI + container mocké, comme `test_send_back_cleanup.py` / `test_validation_cascade.py`).

Vérification à chaque étape : `uv sync --extra dev && uv run --extra dev pytest -q -p no:cacheprovider`
ciblé, puis suite complète en fin d'étape ; ruff ciblé sur les fichiers touchés.

## Étapes

1. **Mesure de la re-préparation** (sans code produit). Sur une copie de la base de prod
   (`sqlite3 backup` dans le scratchpad, clés API passées une à une), chronométrer
   `build_transfers_batch` deux fois de suite sur l'ensemble des `VALIDATED` (froid puis cache
   chaud). → vérifier : 2ᵉ passage ≲ 5 s pour ~20 fichiers. Sinon : s'arrêter et revoir la
   stratégie avec l'utilisateur (préparation à la demande, avant rangement seulement).

2. **Modèle de l'écran** : nouveau module `src/web/import_state.py`, fonction pure
   `build_import_view(pendings, validated, batch, workflow_progress) -> ImportView`
   (groupes à arbitrer / doublons / prêts / en préparation / en cours de téléchargement,
   regroupement série + saison, compteurs, destination relative, `ready_transfers`).
   → tests unitaires : classement de chaque statut, doublon tranché = prêt, épisodes
   regroupés, rien de préparé = « en préparation ».

3. **Lot périmé et reconstruction** : marquer le lot périmé (`app.state.transfer_batch_stale`)
   et le reconstruire en tâche de fond en reportant les `duplicate_resolution` déjà prises
   (clé titre + année). Factoriser depuis `transfer_prepare` / `_prepare_batch_async`.
   → tests : résolutions conservées après reconstruction ; une reconstruction en cours n'est
   pas lancée deux fois.

4. **Route `/import` + coquille** : `src/web/routes/import_.py` (GET `/import`, fragments
   `/import/overview`, `/import/sidebar`), templates `templates/import/` : `index.html`,
   `_sidebar.html` (filtres, puces, intertitres), `_overview.html`, `_footer.html`. CSS dans
   `style.css` (puces : rond ambre, carré rose, rond vide vert). Enregistrer le routeur dans
   `app.py`. → tests : page rendue avec chaque statut, compteurs du pied, bouton désactivé à 0.

5. **Arbitrage en place** : GET `/import/item/{id}` (fragment de droite, cartes candidats et
   recherche réutilisant `_candidate_card.html` / `_search_form.html` déplacés sous
   `templates/import/`), POST `/import/item/{id}/choose` (validation + cascade, lot périmé,
   renvoie le fichier suivant à arbitrer ou la vue d'ensemble), `/ignore`, recherche, lecture
   (endpoints existants rebranchés). Raccourcis 1, 2… en JS local au fragment.
   → tests : choisir enchaîne sur le suivant puis sur la vue d'ensemble ; cascade série ;
   ignorer retire de la liste.

6. **Changer et doublons** : POST `/import/item/{id}/change` (logique de `send-back`,
   factorisée), POST `/import/duplicate` (logique de `resolve-duplicate`), dialogue de
   comparaison réutilisé. → tests : « Changer » sur un épisode renvoie toute la série en
   arbitrage et la retire du lot ; doublon tranché passe en prêt.

7. **Rangement partiel** : POST `/import/store` ne transfère que `ready_transfers`
   (factoriser `transfer_start`), progression et conflits via les SSE existants, compte rendu
   `_report.html` (rangés avec fiche, rangés sans fiche, ignorés, en téléchargement).
   → test clé : lot avec 1 prêt + 1 doublon non tranché + 1 à arbitrer → seul le prêt est
   transféré, les deux autres restent avec leurs choix ; lot reconstruit ensuite.

8. **Rescanner** : bouton qui lance le workflow (réutilise `workflow_start`), progression
   dans la zone de droite, puis vue d'ensemble avec « en cours de téléchargement » et cas
   particuliers TVDB (fragments anomalies réutilisés). → tests : fin de scan ⇒ lot périmé ;
   motifs du garde-fou affichés.

9. **Retrait des anciennes pages** : GET `/workflow`, `/validation`, `/validation/{id}`,
   `/transfer` → redirection 303 vers `/import` ; navigation (`base.html`) et accueil
   (`home.html`) pointés vers `/import` ; suppression des templates de page devenus inutiles
   et du bouton « Simuler » ; garder les endpoints encore appelés. Adapter les tests existants
   qui visaient ces pages. → tests : redirections ; `grep` sans lien mort vers les anciennes
   pages dans les templates.

10. **Essai réel + finitions** : copie de la base de prod, serveur du worktree sur un autre
    port, parcours complet (scan → arbitrage → doublon → rangement partiel) ; vérifier
    l'affichage téléphone (colonne au-dessus). README : section « Import » remplaçant
    Traitement / Validation / Transfert, Dépannage mis à jour. Suite complète verte, ruff
    ciblé. Commit `feat(web): écran Import unique…`, `uv run cz bump --yes`, PR (sans
    fusion sans demande explicite).

## Risques

- **Durée de reconstruction** du lot (étape 1 la mesure avant tout).
- **État en mémoire** partagé entre onglets : une seule reconstruction / un seul transfert à
  la fois (verrous déjà présents pour le transfert, à ajouter pour la préparation).
- **Templates servis à chaud** depuis le checkout principal : tout se fait dans le worktree ;
  redémarrage du service uniquement après fusion.
- Tests existants des pages retirées : à migrer, pas à supprimer sans équivalent.
