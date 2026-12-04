"""N6 — Doublon film « plat » + résolution « Remplacer » (keep_new) dans le web.

Lot 3 : DuplicateDetector détecte désormais les films rangés en fichiers plats
(video/Films/<Genre>/<Lettre>/Titre (Année).mkv) mais renvoie
existing_dir = le DOSSIER de subdivision. Le chemin keep_new du web
(_sandbox_existing, transfer.py:742-770) déplace alors tout ce dossier storage
vers le sandbox et rmtree le dossier de symlinks : tous les films de la lettre
disparaissent de la bibliothèque, pas seulement le doublon.
"""
from src.services.duplicate_detector import DuplicateDetector
from src.web.routes.transfer import _sandbox_existing


def test_keep_new_only_sandboxes_the_duplicate(tmp_path):
    storage, video, sandbox = tmp_path / "storage", tmp_path / "video", tmp_path / "sandbox"
    s_dir = storage / "Films" / "Comédie" / "D"
    v_dir = video / "Films" / "Comédie" / "D"
    s_dir.mkdir(parents=True); v_dir.mkdir(parents=True)
    names = ["Dikkenek (2006) FR AC3 x264 1080p.mkv",
             "Le Dîner de cons (1998) FR AC3 x264 1080p.mkv",
             "Le Dernier Métro (1980) FR AC3 x264 720p.mkv"]
    for n in names:
        (s_dir / n).write_bytes(b"x")
        (v_dir / n).symlink_to(s_dir / n)

    match = DuplicateDetector().detect_duplicate(
        title="Dikkenek", year=2006, video_dir=video, is_series=False)
    print("existing_dir =", match.existing_dir if match else None)
    assert match is not None

    # Ce que fait le web sur « Remplacer » pour un film (episode_key=None)
    _sandbox_existing(match.existing_dir, sandbox, storage, video, episode_key=None)

    survivors = sorted(p.name for p in s_dir.glob("*.mkv")) if s_dir.exists() else []
    moved = sorted(p.name for p in sandbox.rglob("*.mkv"))
    print("restés en storage :", survivors)
    print("partis au sandbox :", moved)
    print("symlinks restants :", sorted(p.name for p in v_dir.glob("*")) if v_dir.exists() else "dossier supprimé")
    assert moved == [names[0]], "seul le doublon devait partir au sandbox"
