"""
Dépendances partagées de l'application web.

Fournit les templates Jinja2 utilisées par toutes les routes.
"""

import ipaddress
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from ..version import get_version

_WEB_DIR = Path(__file__).parent

templates = Jinja2Templates(directory=_WEB_DIR / "templates")

# Version dynamique (source unique : src/version.py) — dispo dans tous les templates
templates.env.globals["app_version"] = f"CineOrg v{get_version()}"
# Numéro seul, pour le bandeau où le nom de l'app est déjà affiché
templates.env.globals["app_version_number"] = get_version()


# Cache-buster pour les assets statiques (invalidé à chaque modif CSS ou JS)
def _asset_version() -> str:
    """Retourne le mtime le plus récent des CSS/JS pour busting du cache navigateur.

    Ne suivre que style.css laissait l'URL des scripts inchangée après une
    modification JS seule : le navigateur gardait l'ancien script en cache.
    """
    static = _WEB_DIR / "static"
    try:
        mtimes = [
            p.stat().st_mtime for p in static.rglob("*") if p.suffix in (".css", ".js")
        ]
    except OSError:
        return "0"
    return str(int(max(mtimes))) if mtimes else "0"


templates.env.globals["asset_version"] = _asset_version

# Profils lecteur accessibles dans tous les templates (sélecteur de profil + identité)
from ..player_profiles import load_profiles as _load_profiles  # noqa: E402

templates.env.globals["get_player_profiles"] = _load_profiles


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def _plain_host(host: str) -> str:
    """Adresse sous sa forme usuelle (« ::ffff:127.0.0.1 » → « 127.0.0.1 »)."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    return str(getattr(address, "ipv4_mapped", None) or address)


def is_master_request(request) -> bool:
    """Vrai si la requête vient de la machine maître (le serveur lui-même).

    Accepte la boucle locale, et un navigateur du serveur qui l'ouvre par son
    adresse réseau (ex. http://192.168.1.15:8000) : l'adresse cliente est alors
    l'adresse locale de la connexion. Un autre poste ne peut pas la présenter.
    """
    if not request or not getattr(request, "client", None):
        return False
    host = _plain_host(request.client.host)
    if host in _LOOPBACK_HOSTS:
        return True
    server = request.scope.get("server")
    return bool(server) and _plain_host(server[0]) == host


def master_only(request) -> HTMLResponse | None:
    """Refus 403 pour une modification demandée d'un autre poste, sinon None."""
    if is_master_request(request):
        return None
    return HTMLResponse(
        "<p>Modification autorisée uniquement depuis la machine maître.</p>",
        status_code=403,
    )


def require_master(request: Request) -> None:
    """Dépendance FastAPI refusant (403) toute requête hors machine maître."""
    if not is_master_request(request):
        raise HTTPException(
            status_code=403,
            detail="Modification autorisée uniquement depuis la machine maître.",
        )


# Pour masquer, hors de la machine maître, les boutons qui seraient refusés
templates.env.globals["is_master_request"] = is_master_request

# Profils spectateurs légers et formatage des timestamps de reprise
from ..services.viewer_state import format_timestamp as _format_timestamp  # noqa: E402
from .viewer import (  # noqa: E402
    get_current_viewer as _get_current_viewer,
    get_viewer_profiles as _get_viewer_profiles,
)

templates.env.globals["get_viewer_profiles"] = _get_viewer_profiles
templates.env.globals["get_current_viewer"] = _get_current_viewer
templates.env.globals["format_timestamp"] = _format_timestamp
