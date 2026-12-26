# Détecteur de découpage de saison — spec

Date : 2026-12-26 · Branche `feat/detecteur-decoupage` · État : validée par l'utilisateur le 2026-12-26, livrée sur la branche, critères 1 à 8 vérifiés

## Problème
Certaines releases coupent un épisode en deux (pilote ou final double). La saison compte alors
plus de fichiers que TVDB n'a d'épisodes et tous les numéros suivants sont décalés. Aujourd'hui
CineOrg ne signale que les épisodes *au-delà* du compte TVDB : les autres sont validés
automatiquement et rangés sous le mauvais numéro et le mauvais titre.

Cas de référence, Defiance S01 : 13 fichiers, 12 épisodes TVDB (85 min puis 11 × 45 min).
E01 (47 min) + E02 (43 min) forment le pilote ; E03–E13 sont les épisodes 2 à 12.

## Objectif
Repérer ces saisons au scan, proposer la fusion, et l'exécuter après **un clic**.
La fusion entièrement automatique est hors périmètre : elle fera l'objet d'une décision
ultérieure, au vu des premières saisons traitées.

## Détection (au scan, avant la validation automatique)
Pour chaque saison ayant plus de fichiers que TVDB n'a d'épisodes, chercher les découpages en
groupes de 1 à 3 fichiers consécutifs qui redonnent les durées officielles.

Une fusion est proposée si **toutes** ces conditions sont réunies :
- série identifiée sans ambiguïté (règle de similarité déjà en place) ;
- fichiers d'un même dossier, numérotés de 1 à N sans trou ni doublon ;
- durée TVDB connue pour tous les épisodes de la saison ;
- écart par épisode ≤ 12 % de la durée officielle, avec un minimum de 4 min ;
- **une seule** solution ;
- parties à réunir de mêmes caractéristiques vidéo et audio (codec, profil, définition, cadence,
  canaux, langues, ordre des pistes) ;
- aucun fichier de la saison déjà rangé, et pas de découpage alternatif déjà accepté.

Si une condition manque, le bloc « Cas particuliers » actuel s'affiche avec la raison.
Dans les deux cas, **toute la saison** reste en attente : rien n'est validé automatiquement.
La commande `process` applique la même mise en attente, mais la fusion se lance depuis le web.

## Écran Import
Le bloc « Cas particuliers » affiche la correspondance complète :
« E01 (47 min) + E02 (43 min) → S01E01 *Pilot* (90 min, officiel 85) », « E03 → S01E02 »…
Boutons : **Fusionner et renuméroter**, puis ceux qui existent déjà (découpage alternatif,
ignorer, corbeille). Une piste absente de l'une des parties est signalée avant le clic.

## Fusion (après le clic)
1. Tâche de fond avec progression ; refusée si un scan ou un rangement tourne.
2. Contrôle de l'espace libre, puis `ffmpeg -f concat -c copy`, sans réencodage, avec la durée
   vidéo de chaque partie imposée pour garder une cadence régulière à la jointure.
3. Sortie dans le dossier du pack, sous un nom temporaire ignoré du scan, puis renommage.
4. Contrôle : durée à 1 s près, pistes attendues présentes, lecture correcte autour de la jointure.
   En cas d'échec : sortie supprimée, aucune renumérotation, message clair.
5. Les fichiers de la saison passent en « Prêts » avec leur nouveau numéro. **Rien n'est rangé** :
   le bouton de rangement habituel reste la dernière étape, avec la détection de doublons.

Seules les pistes communes à toutes les parties sont gardées (Defiance : la seconde piste SDH
anglaise de E02 est perdue ; vidéo, 2 pistes audio et 2 sous-titres sont conservés).

## Données
Nouvelle table `episode_remaps`, une ligne par fichier source, clé = chemin : série TVDB, numéros
d'origine et cible, chemin du fichier fusionné pour les parties réunies. Table créée par
`create_all`, aucune table existante modifiée. Elle sert à :
- **renuméroter** : un point d'accès unique remplace la lecture directe du nom de fichier partout
  où le numéro d'épisode est déterminé (`batch_builder`, `auto_validator`, `validation`) ;
- **ne pas reproposer** les parties réunies tant que le fichier fusionné existe.

`EpisodeDetails` reçoit la durée TVDB (`runtime`) ; la clé de cache des épisodes change, sinon les
anciennes entrées n'auraient pas ce champ.

## Partage BitTorrent
Les parties d'origine ne sont ni modifiées ni déplacées. Au rangement du fichier fusionné, elles
reçoivent une entrée `hardlinks` avec la rétention habituelle. La purge bloque aujourd'hui toute
vidéo sans second lien (« copie unique ») : exception pour une partie réunie, **seulement** si le
fichier fusionné rangé existe sur disque. Sinon le blocage reste. Le fichier fusionné lui-même ne
laisse pas de lien dans les téléchargements.

## Critères d'acceptation
1. Defiance (durées réelles) : une seule solution, E01+E02 puis E03–E13 → 2–12.
2. Saison uniforme (12 × 45 min), durée manquante, deux solutions, trou de numérotation, codecs
   différents, fichier déjà rangé : aucune fusion proposée, raison affichée.
3. Une saison en excédent n'est jamais validée automatiquement, même en partie.
4. Fusion de deux petites vidéos générées : durée, pistes et cadence contrôlées. Échec simulé :
   aucun reste sur disque, numéros inchangés.
5. Après fusion et rangement : bons numéros et titres TVDB ; un nouveau scan ne repropose rien.
6. Purge : partie autorisée si le fichier fusionné existe, bloquée sinon.
7. Essai complet sur une **copie** de Defiance S01 et une base séparée, écran vérifié à l'œil.
8. Suite complète verte, aucune nouvelle erreur ruff sur les fichiers touchés, README à jour.

## Essais déjà faits (2026-12-26, sur les vrais fichiers, en lecture seule)
- Recherche de solution : unique pour Defiance ; aucune avec un canon uniforme de 45 min.
- Fusion E01+E02 : 16 s, 1,8 Go, 90 min 5 s, 5 pistes ; images espacées de 41,7 ms à la jointure
  avec la durée imposée (un écart de 59 ms sans).

## Defiance dans la vraie bibliothèque (après livraison, sur accord explicite)
S01E13 est déjà rangé et un découpage alternatif de 13 épisodes est enregistré : le détecteur
refuserait donc ce pack. Il faudra remettre E13 en attente et retirer ce découpage, puis choisir
entre ces fichiers 1080p et les 720p existants.

## Étapes
1. Durées TVDB et recherche de solution. 2. Table et numéro d'épisode centralisé.
3. Détection au scan (web et `process`). 4. Fusion et contrôles. 5. Écran. 6. Purge.
7. Essai sur copie, README, PR.

## Résultat de l'essai sur copie (2026-12-26)
Application réelle, base neuve, réponses TVDB réelles rejouées hors ligne. E01 et E02 entiers,
E03–E13 réduits à leurs 130 premiers Mo. 12 épisodes rangés avec les bons numéros et titres,
90 min 5 s pour le pilote, son continu à la jointure, parties suivies dans `hardlinks`, rien de
reproposé au scan suivant. Fusion et contrôle : environ 40 s.

Écart avec la spec : la progression est une barre animée sans pourcentage. Lire la taille du
fichier en cours d'écriture sur le NAS bloquait l'interface jusqu'à 16 s.
