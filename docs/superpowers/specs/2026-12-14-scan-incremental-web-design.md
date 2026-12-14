# Scan incrémental de l'écran Import — spec

Date : 2026-12-14 · Suite de l'écran Import unique (PR #43, v2.30.0).

## Problème
« Rescanner » (écran `/import`) lance `_run_web_workflow`, dont l'étape 1 supprime
toutes les `PendingValidation` et tous les `VideoFile`. Les choix manuels pas encore
rangés (candidats choisis, doublons tranchés) sont perdus et à refaire.

## Décisions (validées par l'utilisateur)
- Scan incrémental **dans l'écran web seulement** : la commande `process` ne change pas.
- Un fichier **ignoré** (REJECTED) **revient à chaque scan**, comme aujourd'hui.
- Pas de bouton « Tout réanalyser » en plus (hypothèse : « Changer » suffit à corriger un choix).

## Comportement
Le scan web compare la file au résultat du scan, fichier par fichier, par **chemin** :

| Fichier | Effet |
|---|---|
| Dans la file et trouvé par le scan, non ignoré | Conservé tel quel (statut, candidats, choix) ; aucun appel API |
| Trouvé par le scan, absent de la file | Analysé (matching) comme aujourd'hui |
| Dans la file mais plus trouvé par le scan (supprimé, renommé, rangé ailleurs) | Retiré (pending + video_file) |
| Ignoré (REJECTED) | Retiré puis, s'il est trouvé, réanalysé comme un nouveau fichier |

- **Validation automatique** : seulement sur les nouveaux fichiers. Les détections
  d'homonymes et de décalage de saison regardent toutes les entrées PENDING (anciennes
  et nouvelles), pour ne pas valider seul un épisode qui éclaterait une série.
- **Cas particuliers TVDB** : détection inchangée (toute la file).
- **Écran** : la confirmation « N choix seront à refaire » disparaît ; la colonne affiche
  « Scan de HH:MM · N nouveau(x) » (et « · M retiré(s) » s'il y en a).
- Le lot préparé est marqué périmé après le scan (déjà le cas) ; les doublons tranchés
  sont reportés par `_carry_duplicate_resolutions` (déjà le cas).

## Limite assumée
Le scan web est toujours lancé sur « all » (Films + Séries). Le paramètre `filter_type`
reste : avec un filtre, les entrées de l'autre type ne sont pas retirées (on ne retire
que les absents du type scanné… simplification : on ne retire rien hors du type scanné
en ne retirant que si le filtre est « all »).

## Critères de succès
- Test : une entrée VALIDATED dont le fichier est retrouvé garde son statut et son choix,
  sans appel au matching.
- Test : une entrée dont le fichier n'est plus trouvé est retirée.
- Test : une entrée REJECTED est réanalysée.
- Test : seule la nouvelle entrée passe par l'auto-validation.
- Suite complète verte ; README (section Import + Dépannage) à jour.
