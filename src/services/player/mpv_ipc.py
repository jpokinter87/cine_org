"""Client JSON IPC minimal pour interroger la position courante de mpv local."""

from __future__ import annotations

import json
import socket
from pathlib import Path


def _send_mpv_command(sock: socket.socket, command: list) -> object | None:
    payload = (json.dumps({"command": command}) + "\n").encode("utf-8")
    sock.sendall(payload)
    buf = b""
    while b"\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            return None
        buf += chunk
    line = buf.split(b"\n", 1)[0]
    try:
        resp = json.loads(line.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    if resp.get("error") == "success":
        return resp.get("data")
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
        raw_pos = _send_mpv_command(sock, ["get_property", "time-pos"])
        if raw_pos is None:
            return None
        raw_dur = _send_mpv_command(sock, ["get_property", "duration"])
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
