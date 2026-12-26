"""N2 — Profil SSH dont la commande contient des arguments (cas réel :
« env DISPLAY=:0 mpv ») : shlex.quote(cmd) en fait un seul mot → la commande
distante devient introuvable (code 127)."""
import subprocess
from pathlib import Path
from unittest.mock import patch

from src.web.routes.library import player


def test_remote_command_with_arguments(tmp_path):
    captured = {}

    def fake_popen(args, **kw):
        captured["args"] = args
        class P:  # noqa: D401
            pid = 1
        return P()

    profile = {"ssh_user": "user", "ssh_host": "salon", "command": "env DISPLAY=:0 echo",
               "remote_path_prefix": None, "local_path_prefix": None}
    with patch.object(player.subprocess, "Popen", fake_popen):
        player._launch_ssh(profile, Path("/media/Films/L'Été (2020).mkv"))
    remote_cmd = captured["args"][-1]
    print("remote_cmd =", remote_cmd)
    # Ce que fera le shell distant (simulé localement avec sh -c)
    r = subprocess.run(["sh", "-c", remote_cmd], capture_output=True, text=True)
    print("rc =", r.returncode, "stderr =", r.stderr.strip())
    assert r.returncode == 0
