"""Client JSON IPC minimal pour interroger la position courante de mpv local."""

from __future__ import annotations

import json
import socket
from pathlib import Path


def _send_mpv_command(
    sock: socket.socket,
    buf: bytearray,
    command: list,
    request_id: int,
) -> object | None:
    """Envoie une commande IPC et lit les lignes jusqu'à la réponse correspondante.

    Ignore les événements asynchrones mpv (``seek``, ``playback-restart``, etc.)
    qui arrivent sur le socket entre deux commandes.
    """
    payload = (
        json.dumps({"command": command, "request_id": request_id}) + "\n"
    ).encode("utf-8")
    sock.sendall(payload)

    for _ in range(64):
        while b"\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                return None
            buf.extend(chunk)

        nl_idx = buf.index(b"\n")
        line = bytes(buf[:nl_idx])
        del buf[: nl_idx + 1]

        try:
            resp = json.loads(line.decode("utf-8", errors="replace"))
        except ValueError:
            continue

        if not isinstance(resp, dict) or "event" in resp:
            # Événement asynchrone mpv : continuer à lire la vraie réponse
            continue

        resp_id = resp.get("request_id")
        if resp_id is not None and resp_id != request_id:
            continue

        if resp.get("error") == "success":
            return resp.get("data")
        return None

    return None


def query_mpv_progress(
    socket_path: Path | str, timeout: float = 0.5
) -> tuple[int, int | None] | None:
    """Lit ``(position_seconds, duration_seconds)`` sur un socket IPC mpv.

    Retourne ``None`` si le socket n'existe pas, est fermé ou ne répond pas.
    """
    path = Path(socket_path)
    if not path.exists():
        return None

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
        buf = bytearray()
        raw_pos = _send_mpv_command(sock, buf, ["get_property", "time-pos"], 1)
        if raw_pos is None:
            return None
        raw_dur = _send_mpv_command(sock, buf, ["get_property", "duration"], 2)
        pos = max(0, int(float(raw_pos)))
        dur = max(0, int(float(raw_dur))) if raw_dur is not None else None
        return pos, dur
    except (OSError, ValueError, TypeError):
        return None
    finally:
        try:
            sock.close()
        except OSError:
            pass
