# Versions multiples d'un film — design (2026-12-16)

## Besoin

Conserver volontairement deux versions d'un même film (ex. Interstellar AV1 4K et
HEVC 2160p IMAX) et pouvoir choisir la version à lire depuis la fiche. La vignette
signale qu'il existe plusieurs versions.

## Constat (cause racine)

- `MovieRepository.save()` retrouve la fiche par `tmdb_id` et **écrase** `file_path` :
  la dernière version transférée remplace l'autre sur la fiche, l'autre fichier et son
  symlink restent sur disque sans fiche.
- Au transfert web, « Garder les deux » fait en pratique la même chose que « Garder le
  nouveau » : l'ancien est déplacé dans `.sandbox` (`_sandbox_existing`).
- Recensement : 41 films avec deux fichiers physiques distincts dans `video/`, une seule
  version rattachée. Arbitrage film par film :
  `2026-12-16-versions-multiples-recensement.md`.

## Décisions

1. **Table `movie_versions`** (sur le modèle de `movie_parts`) : chaque version
   supplémentaire porte `file_path`, `symlink_path`, `resolution`, `codec_video`,
   `codec_audio`, `file_size_bytes`. La version principale reste portée par
   `MovieModel` (aucun autre module n'est modifié dans sa lecture de `file_path`).
2. **Version par défaut = meilleure qualité**, calculée avec le score des doublons
   (`_score_file_info` : résolution, codecs, débits normalisés). À chaque rattachement,
   si une version secondaire est meilleure que la principale, elles sont **permutées** :
   « Visionner » (fiche, Jellyfin, partage…) lance donc toujours la meilleure.
3. **Fiche** : bloc « Versions » (comme le bloc « Parties ») listant chaque version
   (résolution · codec vidéo · codec audio · taille), la principale marquée
   « par défaut », un bouton lecture par ligne (`/library/movie-versions/{id}/play`
   et `/stream`).
4. **Vignette** : badge « N versions » quand le film a au moins une version
   supplémentaire.
5. **Transfert** : pour un **film**, « Garder les deux » conserve l'existant en place et
   rattache le nouveau fichier comme version (plus de sandbox). Les séries gardent leur
   comportement actuel (hors périmètre).
6. **Suppression / corbeille** : la suppression d'une fiche retire aussi les symlinks des
   versions et les archive (`_movie_versions`) ; la restauration les recrée. L'audit
   sandbox considère les fichiers de versions comme rattachés.
7. **Rattachement des cas existants** : service `movie_versions` (rattacher, promouvoir,
   retirer une version) + CLI `link-movie-version` (simulation par défaut, `--apply`).
   Retirer un fichier = déplacement vers `storage/.trash` en conservant le chemin
   relatif + suppression du symlink (jamais d'effacement définitif).
8. **Caractères invisibles** (U+200E…) : retirés des noms générés par le renommage ;
   les fichiers existants touchés (Zoe, mon amie morte ; On s'attache…) sont renommés.

## Hors périmètre

- Versions d'épisodes de séries.
- Jellyfin et partage éphémère n'exposent que la version par défaut.
- Copie 1080p x265 d'Interstellar présente dans `.sandbox` (à arbitrer à part).

## Critères de succès

- Les 7 films cochés affichent 2 versions lisibles, la meilleure par défaut, et un
  badge « 2 versions » sur la vignette.
- Les 33 fichiers non retenus sont dans `storage/.trash`, fiches pointant sur la
  version gardée.
- Un nouveau transfert « Garder les deux » d'un film crée une version.
- Tests ciblés verts, ruff propre sur les fichiers modifiés.
