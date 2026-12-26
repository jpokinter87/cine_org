"""
Client TMDB pour la recherche et recuperation de metadonnees films.

Implemente l'interface IMediaAPIClient pour TMDB (The Movie Database).
Utilise le cache persistant et le mecanisme de retry pour gerer
le rate limiting.

Usage:
    cache = APICache()
    client = TMDBClient(api_key="your_key", cache=cache)
    results = await client.search("Avatar", year=2009)
    details = await client.get_details("19995")
    await client.close()
"""

from typing import Optional

import httpx

from src.adapters.api.cache import APICache
from src.adapters.api.retry import request_with_retry
from src.core.ports.api_clients import (
    MAX_CREDIT_ACTORS,
    IMediaAPIClient,
    MediaDetails,
    SearchResult,
)
from src.utils.constants import TMDB_GENRE_MAPPING, TMDB_TV_GENRE_MAPPING


class TMDBClient(IMediaAPIClient):
    """
    Client API TMDB pour les metadonnees de films.

    Implemente IMediaAPIClient avec:
    - Recherche de films par titre (avec filtre annee optionnel)
    - Recuperation des details complets d'un film
    - Cache persistant (24h recherches, 7j details)
    - Retry automatique sur rate limiting (429)

    Attributes:
        TMDB_BASE_URL: URL de base de l'API TMDB v3
        TMDB_IMAGE_BASE_URL: URL de base pour les images (posters)

    Example:
        cache = APICache()
        client = TMDBClient(api_key="xxx", cache=cache)

        results = await client.search("Inception", year=2010)
        if results:
            details = await client.get_details(results[0].id)
            print(f"{details.title} ({details.year}) - {details.genres}")

        await client.close()
    """

    TMDB_BASE_URL = "https://api.themoviedb.org/3"
    TMDB_IMAGE_BASE_URL = "https://image.tmdb.org/t/p/w500"

    def __init__(self, api_key: str, cache: APICache) -> None:
        """
        Initialise le client TMDB.

        Args:
            api_key: Cle API TMDB (Read Access Token v4)
            cache: Instance APICache pour le caching des resultats
        """
        self._api_key = api_key
        self._cache = cache
        self._client: Optional[httpx.AsyncClient] = None

    def _get_client(self) -> httpx.AsyncClient:
        """
        Retourne le client HTTP, le cree si necessaire (lazy init).

        Supporte les deux modes d'authentification TMDB:
        - API Key v3 (32 caracteres hex) : passe en parametre api_key
        - Read Access Token v4 (long JWT) : passe en header Bearer

        Returns:
            httpx.AsyncClient configure pour l'API TMDB
        """
        if self._client is None or self._client.is_closed:
            # Detecter le type de cle : v3 (32 hex) vs v4 (long JWT)
            is_v4_token = len(self._api_key) > 40

            headers = {"Accept": "application/json"}
            params = {}

            if is_v4_token:
                headers["Authorization"] = f"Bearer {self._api_key}"
            else:
                # API Key v3 : passer en parametre de requete
                params["api_key"] = self._api_key

            self._client = httpx.AsyncClient(
                base_url=self.TMDB_BASE_URL,
                headers=headers,
                params=params,
                timeout=30.0,
            )
        return self._client

    @property
    def source(self) -> str:
        """Retourne l'identifiant de la source API."""
        return "tmdb"

    async def search(
        self,
        query: str,
        year: Optional[int] = None,
    ) -> list[SearchResult]:
        """
        Recherche des films par titre.

        Utilise le pattern cache-first: verifie le cache AVANT de faire
        un appel API. Les resultats sont caches pour 24 heures.

        Args:
            query: Titre du film a rechercher
            year: Annee de sortie optionnelle pour filtrer

        Returns:
            Liste de SearchResult (vide si aucun resultat)
        """
        # Build cache key (sans l'annee car on ne filtre plus par annee)
        cache_key = f"tmdb:search:{query}"

        # CACHE-FIRST: Check cache before API call
        cached = await self._cache.get(cache_key)
        if cached is not None:
            return cached

        # Cache miss - make API request
        client = self._get_client()
        params = {
            "query": query,
            "language": "fr-FR",
            "include_adult": "false",
        }
        # Note: On ne filtre PAS par annee dans la requete API car l'annee
        # dans les noms de fichiers est souvent decalee de ±1 an (sortie FR
        # vs sortie originale). L'annee est utilisee pour le scoring ensuite.

        response = await request_with_retry(
            client, "GET", "/search/movie", params=params
        )
        data = response.json()

        # Transform results
        results = []
        for item in data.get("results", []):
            # Extract year from release_date (format: YYYY-MM-DD)
            release_date = item.get("release_date", "")
            item_year = int(release_date[:4]) if release_date else None

            # Extraire titre localise (FR) et titre original
            localized_title = item.get("title", "")
            original_title = item.get("original_title", "")

            results.append(
                SearchResult(
                    id=str(item["id"]),
                    title=localized_title or original_title,
                    original_title=original_title
                    if original_title != localized_title
                    else None,
                    year=item_year,
                    source=self.source,
                )
            )

        # Cache results
        await self._cache.set_search(cache_key, results)

        return results

    async def get_details(
        self, media_id: str, *, skip_cache: bool = False
    ) -> Optional[MediaDetails]:
        """
        Recupere les details complets d'un film.

        Utilise le pattern cache-first: verifie le cache AVANT de faire
        un appel API. Les details sont caches pour 7 jours.

        Args:
            media_id: ID TMDB du film
            skip_cache: Si True, ignore le cache et force un appel API

        Returns:
            MediaDetails avec toutes les informations, ou None si non trouve
        """
        # Build cache key
        cache_key = f"tmdb:details:{media_id}"

        # CACHE-FIRST: Check cache before API call
        if not skip_cache:
            cached = await self._cache.get(cache_key)
            if cached is not None:
                return cached

        # Cache miss - make API request avec credits
        client = self._get_client()
        try:
            response = await request_with_retry(
                client,
                "GET",
                f"/movie/{media_id}",
                params={"language": "fr-FR", "append_to_response": "credits"},
            )
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise

        data = response.json()

        # Extract year from release_date
        release_date = data.get("release_date") or ""
        try:
            year = int(release_date[:4]) if len(release_date) >= 4 else None
        except ValueError:
            year = None

        # Extract genres (French names from API, fallback to mapping)
        genres = tuple(
            genre.get("name") or TMDB_GENRE_MAPPING.get(genre.get("id"), "Inconnu")
            for genre in (data.get("genres") or [])
            if isinstance(genre, dict)
        )

        # Build poster URL
        poster_path = data.get("poster_path")
        poster_url = f"{self.TMDB_IMAGE_BASE_URL}{poster_path}" if poster_path else None

        # Convert runtime from minutes to seconds
        runtime_minutes = data.get("runtime")
        duration_seconds = runtime_minutes * 60 if runtime_minutes else None

        # Extract credits: director and main cast
        director = None
        cast: tuple[str, ...] = ()
        credits_data = data.get("credits") or {}

        # Find director in crew
        for crew_member in credits_data.get("crew") or []:
            if crew_member.get("job") == "Director":
                director = crew_member.get("name")
                break

        # Get top 4 actors from cast
        cast_list = (credits_data.get("cast") or [])[:4]
        cast = tuple(actor.get("name", "") for actor in cast_list if actor.get("name"))

        # Extract vote data
        vote_average = data.get("vote_average")
        vote_count = data.get("vote_count")

        # Extract collection (saga)
        collection = data.get("belongs_to_collection")
        collection_id = collection.get("id") if isinstance(collection, dict) else None
        collection_name = (
            collection.get("name") if isinstance(collection, dict) else None
        )

        details = MediaDetails(
            id=str(data["id"]),
            title=data.get("title", data.get("original_title", "")),
            original_title=data.get("original_title"),
            year=year,
            genres=genres,
            duration_seconds=duration_seconds,
            overview=data.get("overview"),
            poster_url=poster_url,
            director=director,
            cast=cast,
            vote_average=vote_average,
            vote_count=vote_count,
            collection_id=collection_id,
            collection_name=collection_name,
        )

        # Cache results
        await self._cache.set_details(cache_key, details)

        return details

    async def search_tv(
        self,
        query: str,
        year: Optional[int] = None,
    ) -> list[SearchResult]:
        """
        Recherche des series TV par titre.

        Args:
            query: Titre de la serie a rechercher
            year: Annee de premiere diffusion optionnelle

        Returns:
            Liste de SearchResult (vide si aucun resultat)
        """
        cache_key = f"tmdb:search_tv:{query}"

        cached = await self._cache.get(cache_key)
        if cached is not None:
            return cached

        client = self._get_client()
        params = {
            "query": query,
            "language": "fr-FR",
            "include_adult": "false",
        }

        response = await request_with_retry(client, "GET", "/search/tv", params=params)
        data = response.json()

        results = []
        for item in data.get("results", []):
            first_air_date = item.get("first_air_date", "")
            item_year = (
                int(first_air_date[:4])
                if first_air_date and len(first_air_date) >= 4
                else None
            )

            localized_title = item.get("name", "")
            original_title = item.get("original_name", "")

            results.append(
                SearchResult(
                    id=str(item["id"]),
                    title=localized_title or original_title,
                    original_title=original_title
                    if original_title != localized_title
                    else None,
                    year=item_year,
                    source=self.source,
                )
            )

        await self._cache.set_search(cache_key, results)
        return results

    async def get_tv_details(self, tv_id: str) -> Optional[MediaDetails]:
        """
        Recupere les details complets d'une serie TV.

        Inclut les credits (createurs et acteurs principaux).

        Args:
            tv_id: ID TMDB de la serie TV

        Returns:
            MediaDetails avec toutes les informations, ou None si non trouve
        """
        cache_key = f"tmdb:tv_details:{tv_id}"

        cached = await self._cache.get(cache_key)
        if cached is not None:
            return cached

        client = self._get_client()
        try:
            response = await request_with_retry(
                client,
                "GET",
                f"/tv/{tv_id}",
                params={"language": "fr-FR", "append_to_response": "credits"},
            )
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise

        data = response.json()

        # Annee depuis first_air_date
        first_air_date = data.get("first_air_date", "")
        year = (
            int(first_air_date[:4])
            if first_air_date and len(first_air_date) >= 4
            else None
        )

        # Genres (noms FR depuis l'API, fallback sur mapping TV)
        genres = tuple(
            genre.get("name", TMDB_TV_GENRE_MAPPING.get(genre["id"], "Inconnu"))
            for genre in data.get("genres", [])
        )

        # Poster
        poster_path = data.get("poster_path")
        poster_url = f"{self.TMDB_IMAGE_BASE_URL}{poster_path}" if poster_path else None

        # Createur(s) : equivalent du realisateur pour les series
        creators = data.get("created_by", [])
        director = (
            ", ".join(c.get("name", "") for c in creators[:2]) if creators else None
        )

        # Acteurs principaux depuis credits
        cast: tuple[str, ...] = ()
        credits_data = data.get("credits", {})
        cast_list = credits_data.get("cast", [])[:5]
        cast = tuple(actor.get("name", "") for actor in cast_list if actor.get("name"))

        # Notes
        vote_average = data.get("vote_average")
        vote_count = data.get("vote_count")

        details = MediaDetails(
            id=str(data["id"]),
            title=data.get("name", data.get("original_name", "")),
            original_title=data.get("original_name"),
            year=year,
            genres=genres,
            overview=data.get("overview"),
            poster_url=poster_url,
            director=director,
            cast=cast,
            vote_average=vote_average,
            vote_count=vote_count,
            is_tv=True,
        )

        await self._cache.set_details(cache_key, details)
        return details

    async def get_credit_names(self, media_id: str) -> tuple[str, ...]:
        """Acteurs (15 au plus) et réalisateurs d'un film, pour lire son générique."""
        return await self._fetch_credit_names(
            f"/movie/{media_id}", f"tmdb:credit_names:{media_id}", "credits"
        )

    async def get_tv_credit_names(self, tv_id: str) -> tuple[str, ...]:
        """
        Acteurs (15 au plus) et créateurs d'une série TMDB, toutes saisons
        réunies (``credits`` ne donne que la dernière).
        """
        return await self._fetch_credit_names(
            f"/tv/{tv_id}", f"tmdb:tv_aggregate_names:{tv_id}", "aggregate_credits"
        )

    async def _fetch_credit_names(
        self, url: str, cache_key: str, source: str
    ) -> tuple[str, ...]:
        """Noms du générique d'un film ou d'une série (cache de 7 jours)."""
        cached = await self._cache.get(cache_key)
        if cached is not None:
            return cached

        try:
            response = await request_with_retry(
                self._get_client(),
                "GET",
                url,
                params={"language": "fr-FR", "append_to_response": source},
            )
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return ()
            raise

        data = response.json()
        credits_data = data.get(source) or {}
        people = (credits_data.get("cast") or [])[:MAX_CREDIT_ACTORS]
        people += [
            member
            for member in credits_data.get("crew") or []
            if member.get("job") == "Director"
        ]
        people += data.get("created_by") or []
        names = tuple(dict.fromkeys(p["name"] for p in people if p.get("name")))

        # Fiche encore vide : ne pas la figer 7 jours
        if names:
            await self._cache.set_details(cache_key, names)
        return names

    async def find_by_imdb_id(self, imdb_id: str) -> Optional[MediaDetails]:
        """
        Recherche un film ou une série via son ID IMDb.

        Args:
            imdb_id: ID IMDb (format ttXXXXXXX)

        Returns:
            MediaDetails si trouvé, None sinon
        """
        return await self.find_by_external_id(imdb_id, "imdb_id")

    async def find_by_external_id(
        self, external_id: str, external_source: str
    ) -> Optional[MediaDetails]:
        """
        Recherche un film ou une série via un ID externe.

        Utilise l'endpoint TMDB /find/{external_id}.
        Si un film est trouvé, retourne ses détails complets via get_details.

        Args:
            external_id: Valeur de l'ID externe
            external_source: Source TMDB (ex. "imdb_id", "tvdb_id")

        Returns:
            MediaDetails si trouvé, None sinon
        """
        client = self._get_client()
        try:
            response = await request_with_retry(
                client,
                "GET",
                f"/find/{external_id}",
                params={"language": "fr-FR", "external_source": external_source},
            )
        except httpx.HTTPStatusError:
            return None

        data = response.json()

        # Un ID TVDB désigne une série ; sinon les films passent d'abord
        lookups = [("movie_results", self.get_details)]
        lookups.insert(
            0 if external_source == "tvdb_id" else 1,
            ("tv_results", self.get_tv_details),
        )
        for key, get_details in lookups:
            found = data.get(key) or []
            if found:
                return await get_details(str(found[0]["id"]))

        return None

    async def get_external_ids(self, media_id: str) -> Optional[dict[str, str | None]]:
        """
        Recupere les IDs externes (IMDb, Wikidata, etc.) pour un film.

        Args:
            media_id: ID TMDB du film

        Returns:
            Dictionnaire avec les IDs externes, ou None si non trouve
        """
        client = self._get_client()
        try:
            response = await request_with_retry(
                client,
                "GET",
                f"/movie/{media_id}/external_ids",
            )
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise

        data = response.json()

        return {
            "imdb_id": data.get("imdb_id"),
            "wikidata_id": data.get("wikidata_id"),
            "facebook_id": data.get("facebook_id"),
            "instagram_id": data.get("instagram_id"),
            "twitter_id": data.get("twitter_id"),
        }

    async def get_tv_external_ids(self, tv_id: str) -> Optional[dict[str, str | None]]:
        """
        Recupere les IDs externes (IMDb, etc.) pour une serie TV.

        Args:
            tv_id: ID TMDB de la serie TV

        Returns:
            Dictionnaire avec les IDs externes, ou None si non trouve
        """
        client = self._get_client()
        try:
            response = await request_with_retry(
                client,
                "GET",
                f"/tv/{tv_id}/external_ids",
            )
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise

        data = response.json()

        return {
            "imdb_id": data.get("imdb_id"),
            "tvdb_id": data.get("tvdb_id"),
        }

    async def get_tv_seasons_episode_counts(self, tv_id: str) -> dict[int, int]:
        """
        Recupere le nombre d'episodes par saison pour une serie TV.

        Garde-fou anti-homonymes : permet de departager deux candidats TMDB
        portant le meme titre+annee en comparant leurs comptes d'episodes
        avec ceux deja presents en base de donnees.

        Args:
            tv_id: ID TMDB de la serie TV

        Returns:
            Dictionnaire {numero_saison: nombre_episodes} (saison 0 / Specials
            exclue). Vide si la serie est introuvable ou si une erreur survient.
        """
        cache_key = f"tmdb:tv_season_counts:{tv_id}"
        cached = await self._cache.get(cache_key)
        if cached is not None:
            return cached

        client = self._get_client()
        try:
            response = await request_with_retry(client, "GET", f"/tv/{tv_id}")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return {}
            raise

        data = response.json()
        counts: dict[int, int] = {}
        for season in data.get("seasons", []):
            season_number = season.get("season_number")
            episode_count = season.get("episode_count")
            if (
                season_number is not None
                and episode_count is not None
                and season_number >= 1
            ):
                counts[int(season_number)] = int(episode_count)

        await self._cache.set_details(cache_key, counts)
        return counts

    async def get_trailer(
        self, media_id: str, media_type: str = "movie"
    ) -> Optional[dict[str, str]]:
        """Récupère la meilleure bande-annonce YouTube (FR prioritaire, puis EN).

        Résultat mis en cache (`api_cache`) pour éviter les appels répétés.
        Retourne ``{"key": ..., "name": ..., "lang": ...}`` ou ``None``.
        """
        kind = "tv" if media_type in ("tv", "series") else "movie"
        cache_key = f"tmdb:trailer:{kind}:{media_id}"
        cached = await self._cache.get(cache_key)
        if cached is not None:
            return cached or None

        client = self._get_client()
        chosen: Optional[dict[str, str]] = None

        for lang in ("fr-FR", "en-US"):
            try:
                response = await request_with_retry(
                    client,
                    "GET",
                    f"/{kind}/{media_id}/videos",
                    params={"language": lang},
                )
            except httpx.HTTPError:
                continue

            results = response.json().get("results") or []
            yt_videos = [
                v for v in results if v.get("site") == "YouTube" and v.get("key")
            ]
            if not yt_videos:
                continue

            def _priority(v: dict) -> tuple[int, int]:
                vtype = v.get("type") or ""
                type_rank = 2 if vtype == "Trailer" else (1 if vtype == "Teaser" else 0)
                official_rank = 1 if v.get("official") else 0
                return (type_rank, official_rank)

            yt_videos.sort(key=_priority, reverse=True)
            best = yt_videos[0]
            chosen = {
                "key": str(best["key"]),
                "name": str(best.get("name") or "Bande-annonce"),
                "lang": lang,
            }
            break

        # Mémoriser aussi l'absence (dict vide) pour ne pas re-taper TMDB en boucle
        await self._cache.set_details(cache_key, chosen or {})
        return chosen

    async def close(self) -> None:
        """
        Ferme le client HTTP.

        Doit etre appele a la fin de l'utilisation pour liberer
        les ressources reseau.
        """
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None
