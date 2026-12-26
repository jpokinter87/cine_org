"""N9 (round 4) — « Remplacer » un film dont l'existant n'a plus de fichier storage.

Depuis le correctif m4 (8f4f468), `_sandbox_existing` renvoie False quand il ne
trouve pas de chemin storage, et les 4 appelants annulent alors le transfert
(« remplacement non effectué : ancien conservé, sandbox bloqué »). Quand le
dossier existant ne contient que des symlinks cassés (storage déjà disparu), il
n'y a pourtant rien à protéger : le nouveau fichier n'est jamais transféré et le
message est faux. Avant m4, le transfert avait lieu.
Un échec = remplacement bloqué alors qu'aucune copie ne subsiste.
"""
from pathlib import Path

from src.web.routes.transfer import _sandbox_existing


def test_replace_when_existing_storage_is_gone(tmp_path: Path):
    storage = tmp_path / "storage"
    video = tmp_path / "video"
    sandbox = tmp_path / ".sandbox"
    film_dir = video / "Films" / "Drame" / "Amour (2012)"
    film_dir.mkdir(parents=True)
    storage.mkdir()
    gone = storage / "Films" / "Drame" / "Amour (2012)" / "Amour (2012) FR 1080p.mkv"
    (film_dir / gone.name).symlink_to(gone)  # cible absente : symlink cassé

    ok = _sandbox_existing(film_dir, sandbox, storage, video)
    print("_sandbox_existing ->", ok)
    assert ok is not False, "remplacement bloqué alors que l'existant n'a plus de fichier"
