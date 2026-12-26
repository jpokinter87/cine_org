"""P5 — C5 : XSS réfléchi (HTML non échappé) sur les endpoints search-id.

`GET /validation/{pending_id}/search-id` (`src/web/routes/validation.py:479-484`)
et `GET /library/movies/{movie_id}/reassociate/search-id`
(`src/web/routes/library/reassociate.py:435-440`) interpolent `id_type` et
`id_value` bruts dans `HTMLResponse` sans `html.escape`.
Un échec = la balise `<img src=x onerror=...>` est réfléchie telle quelle en HTML.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from src.web.routes.library.reassociate import movie_reassociate_search_by_id
from src.web.routes.validation import search_by_id

PAYLOAD = "<img src=x onerror=alert(1)>"


def _fake_request(validation_service):
    container = MagicMock()
    container.validation_service.return_value = validation_service
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(container=container))
    )


def test_validation_search_by_id_escapes_html():
    service = MagicMock()
    service.get_pending_by_id.return_value = SimpleNamespace(
        id="1", video_file=SimpleNamespace(filename="Film (2020).mkv")
    )
    service.search_by_external_id = AsyncMock(return_value=None)

    resp = asyncio.run(
        search_by_id(
            _fake_request(service),
            pending_id="1",
            id_type="tmdb",
            id_value=PAYLOAD,
        )
    )
    body = resp.body.decode("utf-8")
    print("validation/search-id ->", body)
    assert PAYLOAD not in body, (
        "XSS réfléchi non échappé dans /validation/.../search-id"
    )


def test_reassociate_search_by_id_escapes_html():
    service = MagicMock()
    service.search_by_external_id = AsyncMock(return_value=None)

    resp = asyncio.run(
        movie_reassociate_search_by_id(
            _fake_request(service),
            movie_id=1,
            id_type="tmdb",
            id_value=PAYLOAD,
        )
    )
    body = resp.body.decode("utf-8")
    print("reassociate/search-id ->", body)
    assert PAYLOAD not in body, (
        "XSS réfléchi non échappé dans /library/movies/.../reassociate/search-id"
    )
