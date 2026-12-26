"""Réponse m9 : retirer ``proxy_headers`` ouvrirait les actions réservées.

Derrière un relais local (tunnel, reverse proxy), c'est l'en-tête
X-Forwarded-For, lu par uvicorn pour les seuls clients 127.0.0.1, qui révèle le
vrai poste. Sans lui, tout visiteur du relais passerait pour la machine maître.

À lancer : uv run --extra dev python docs/audits/2026-12-26-preuves/reponse_m9_proxy_headers.py
"""

import asyncio
from types import SimpleNamespace

from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from src.web.deps import is_master_request


def _seen_as_master(proxy_headers: bool) -> bool:
    seen = []

    async def app(scope, _receive, _send):
        client = SimpleNamespace(host=scope["client"][0])
        seen.append(is_master_request(SimpleNamespace(client=client, scope=scope)))

    stack = ProxyHeadersMiddleware(app) if proxy_headers else app
    scope = {
        "type": "http",
        "client": ("127.0.0.1", 5000),
        "server": ("127.0.0.1", 8000),
        "headers": [(b"x-forwarded-for", b"192.168.1.42")],
    }
    asyncio.run(stack(scope, None, None))
    return seen[0]


if __name__ == "__main__":
    for value in (True, False):
        print(
            f"proxy_headers={value} : poste distant vu maître = {_seen_as_master(value)}"
        )
