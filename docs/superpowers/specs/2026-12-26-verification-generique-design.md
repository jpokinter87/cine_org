# Vérification par le générique — spec

Date : 2026-12-26 · Branche `feat/verif-generique` (worktree `../cine_org-verif-generique`) ·
État : validée par l'utilisateur le 2026-12-26, PR 1 ouverte (#58) ; PR 2 (écran Import) terminée sur `feat/verif-generique-import`

## Problème
Quand plusieurs films ou séries portent le même titre, le score (titre, année, durée) ne les
départage pas toujours. Le fichier part alors en arbitrage et l'utilisateur doit l'ouvrir pour
reconnaître l'œuvre. Or le générique contient la réponse : les noms du casting.

Une option existe déjà en CLI (`a`, `src/services/credits_analyzer.py`), mais elle est inopérante :
- `pytesseract` et Pillow ne sont pas installés, alors que l'option se déclare disponible ;
- `TVDBClient.get_details` ne renvoie aucun casting : aucune série TVDB ne peut correspondre ;
- un nom de famille seul compte, et le réalisateur seul suffit à recommander un candidat ;
- seule la fin du fichier est lue, et le web n'y a pas accès.

## Objectif
Sur un fichier à arbitrer, **un clic** lit le générique et recommande le candidat dont le casting y
figure, preuves à l'appui. **L'utilisateur confirme toujours** : rien n'est validé automatiquement.

Hors périmètre : validation automatique, lancement automatique au scan, contrôle des fiches déjà
en bibliothèque, EasyOCR et Claude Vision.

## Mesures de départ (2026-12-26)
Sonde en lecture seule, Tesseract, une image toutes les 6 s sur les 5 premières et 5 dernières
minutes, 4 ou 5 acteurs plus le réalisateur s'il est connu :

| | Au moins 2 noms retrouvés |
|---|---|
| Films | 11 / 14 |
| Séries (un épisode chacune) | 5 / 10 |
| Castings d'autres titres, tirés au hasard | 0 / 7 200 (1 seul nom : environ 1,3 %) |

Durée : 4 à 47 s par fichier. Le début a été utile à 2 films et 2 séries sur les 24 titres.
L'échantillon est petit et les leurres ne sont pas des homonymes : le banc d'essai ci-dessous
doit confirmer les seuils avant l'intégration web.

## Règle de décision
On compare les 10 candidats les mieux notés. Un nom est **propre** à un candidat s'il ne figure
dans le casting d'aucun autre candidat comparé. Le réalisateur compte comme un nom.

Un candidat est **recommandé** si les deux conditions sont réunies :
1. au moins **2 noms propres** retrouvés ;
2. au moins **2 noms propres d'avance** sur chaque rival (2 contre 0, 3 contre 1).

Deux garde-fous ajoutés pendant la PR 1, après deux erreurs du premier banc d'essai :
- **Preuve faible = lecture complète.** Une recommandation n'arrête la lecture que si elle est
  forte : au moins 4 noms propres et la moitié du casting. Sinon toutes les zones sont lues avant de
  conclure. Cas réel : *King Kong* (2005) salue 4 noms de 1933 dans ses dernières minutes, son
  propre casting défile 7 minutes avant la fin.
- **Rival sans casting.** Si un candidat aussi bien noté n'a pas de casting, pas de conclusion. Cas
  réel : *Berlín* (2026), sans casting sur TVDB, partage ses acteurs avec la fiche de 2023.

Sinon, pas de recommandation, et le motif est affiché : aucun texte lisible, aucun nom retrouvé,
un seul nom, candidats trop proches, castings indisponibles.
L'absence de noms n'élimine jamais un candidat. Un candidat sans casting connu est signalé.
Avec un candidat unique, la règle est la même : elle le confirme ou ne conclut pas.

**Comparaison des noms** : sans accents, casse ni ponctuation ; nom **complet**, similarité
`rapidfuzz` ≥ 88 sur une ligne d'OCR. Les noms de moins de 6 caractères sont ignorés, tout comme
ceux d'un seul mot.

### Films : l'année du copyright d'abord (ajout demandé par l'utilisateur le 2026-12-26)
Mesure préalable sur 48 films homonymes : bonne année lue à un an près pour 34, dont 30 dans la
dernière minute ; année d'un rival jamais lue.

1. Lecture de la **dernière minute** (12 images) avant toute autre zone.
2. Années à côté de « © », « (c) » ou « copyright », chiffres romains compris ; on garde la **plus
   récente**, car chansons et archives citent des années antérieures au film.
3. Recommandation immédiate si elle correspond, à un an près, à **un seul** candidat, dont le titre
   concorde avec celui du fichier (seuil habituel de 85 %).
4. Sinon, règle du casting. Un candidat unique ou sans année connue empêche de conclure par l'année.
5. Année et casting contradictoires : pas de recommandation.

Séries : casting seul, le copyright étant celui de l'épisode.
Risque connu : un remake qui cite le copyright de l'original alors que le sien est mal lu.

## Lecture du générique
1. `ffmpeg` extrait une image toutes les 6 s, par saut direct, sans décoder toute la zone.
2. Lecture de la dernière minute, des **5 dernières minutes**, puis, tant que la preuve n'est pas forte, de **5 à 12
   minutes avant la fin** (films seulement, une image toutes les 8 s ; ajouté en PR 1), puis des
   **5 premières minutes**.
3. `tesseract` est appelé directement (`fra+eng`, `--psm 11`), sans dépendance Python.
4. **Séries** : si le fichier ne conclut pas, on cumule les noms de 2 autres épisodes au plus,
   pris dans le **même dossier et la même saison**. Cette limite évite de mélanger deux séries
   homonymes présentes dans le lot.
5. Au plus 4 `ffmpeg` et 8 `tesseract` simultanés, en priorité basse ; 90 s maximum par fichier.
   Les processus sont tués à l'échéance ; les images passent en mémoire, sans fichier temporaire.

La vidéo n'est que lue : ni déplacée, ni modifiée.

## Castings
Nouvelle méthode dans les clients API, qui renvoie jusqu'à **15 acteurs** et le réalisateur :
- **TMDB**, films et séries : `credits`, déjà demandé mais tronqué à 4 ou 5 noms ;
- **TVDB** : `characters` de `/series/{id}/extended`, type `Actor`, triés par `sort`. Vérifié en
  réel : 17 entrées pour Reacher, 30 pour Riverdale.

Elle a sa propre clé de cache (7 jours). `MediaDetails`, les fiches en base et les castings
affichés en bibliothèque **ne changent pas**.

## Écran Import
Bouton **Vérifier par le générique** à côté de « Visionner », sur chaque fichier à arbitrer.
Il est désactivé, avec le motif en infobulle, si `ffmpeg`, `tesseract` ou une langue manque.

```
[Visionner] [Vérifier par le générique] [Ignorer]

Le générique désigne The Killing (2011)
4 noms retrouvés sur 16 : Mireille Enos, Joel Kinnaman, …
```

- La carte recommandée porte un badge « Générique : 4 noms » et passe en tête. Le bouton
  « Choisir » habituel confirme, avec la cascade actuelle sur les épisodes.
- L'analyse est une tâche de fond avec progression ; on peut arbitrer un autre fichier pendant ce
  temps. Une seule à la fois, et refusée si un scan, un rangement ou une fusion tourne.
- Le résultat reste en mémoire et réapparaît en revenant sur le fichier. Il est perdu au
  redémarrage et effacé si les candidats changent. Aucune table ni colonne ajoutée.

## CLI
L'option `a` utilise le même moteur et la même règle, puis demande confirmation.

## Code
- `src/services/credits_analyzer.py` est réécrit : lecture d'un côté, décision en fonction pure de
  l'autre. CLI et web l'appellent tous les deux.
- Les chemins EasyOCR, `pytesseract` et Claude Vision, l'extra `credits` de `pyproject.toml` et
  `scripts/test_credits_analyzer.py` sont **supprimés** : ils deviennent sans usage.
- README (usage, prérequis `tesseract-ocr` et `tesseract-ocr-fra`, dépannage) et
  `docs/association.md` mis à jour.

## Livraison
1. **PR 1** : castings, moteur, CLI et banc d'essai. Résultats du banc présentés à l'utilisateur.
2. **PR 2** : écran Import, seulement si le critère 1 est tenu.

## Banc d'essai
Script en lecture seule sur les films homonymes de la bibliothèque (une trentaine de titres :
*Pinocchio* ×4, *King Kong* ×3, *The Thing* ×2…). Pour chaque fichier, les candidats sont les films
de même titre, et la bonne réponse est la fiche actuelle. Une contradiction est examinée à la main,
car la fiche elle-même peut être fausse. Le script donne aussi le résultat par zone et la durée.

### Résultats (2026-12-26, réglages finaux)

| | Correct | Sans conclusion | Erreur |
|---|---|---|---|
| 121 films homonymes, casting seul | 105 (87 %) | 16 | 0 |
| 121 films homonymes, année puis casting | **110 (91 %)** | 11 | 0 |
| 10 séries, un épisode | 6 | 4 | 0 |
| 10 séries, avec cumul | 8 | 2 | 0 |

L'année suffit pour 84 films sur 121. Durée par film, quatre analyses en parallèle : médiane 5 s
(18 s avec le casting seul), 9 sur 10 sous 41 s, maximum 81 s.
Le script compte une erreur, *Superman* (2025) : vérification faite, **le fichier est bien le film de
1978** (générique « ©1978 », titre interne « Superman (1978) »). La fiche est fausse, pas l'analyse.
Les garde-fous ont été réglés sur une partie de ces mêmes films : le taux réel peut différer.
La ligne « un épisode » date du banc précédent : le script traite ce cas comme un film, donc avec
l'année, ce que l'application ne fait pas.

## Critères d'acceptation
1. Banc d'essai : **aucune recommandation erronée** ; au moins 60 % des films concluent.
2. Séries : sur 10 séries d'au moins 3 épisodes, le cumul conclut au moins aussi souvent qu'un seul
   épisode, sans erreur.
3. Tests de la règle : 2 contre 0 et 3 contre 1 recommandent ; 1 contre 0, 2 contre 1 et 3 contre 2
   ne concluent pas ; un acteur commun à deux candidats ne compte pour aucun.
4. TVDB et TMDB renvoient jusqu'à 15 acteurs (`respx`), et `MediaDetails` est inchangé.
5. Sans `tesseract`, l'option est indiquée indisponible avec la marche à suivre, en CLI et en web.
6. Web : bouton, progression, recommandation, absence de conclusion motivée et refus pendant un
   scan sont testés et vérifiés sur le rendu réel.
7. Aucune analyse ne valide un fichier sans clic « Choisir » ou confirmation CLI (test dédié).
8. À l'échéance, aucun processus ni fichier temporaire ne subsiste.
9. Suite complète verte, aucune nouvelle erreur `ruff` sur les fichiers modifiés.

## Limites connues
Générique absent ou coupé, écriture non latine, lettrages très stylisés, animation (voix
originales au casting, voix françaises au générique), générique de série placé après 5 minutes.
Dans tous ces cas, l'analyse ne conclut pas et l'arbitrage reste celui d'aujourd'hui.
