"""N5 — Combien de films changent de dossier de genre avec le get_priority_genre du lot 3 ?

Lancé deux fois (code de base 1a5214d et HEAD) sur la base de prod ouverte en
lecture seule ; écrit id → dossier de genre dans le fichier passé en argument.
"""
import json
import sqlite3
import sys

from src.services.organizer import _map_genre_to_folder, get_priority_genre

db, out = sys.argv[1], sys.argv[2]
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
res = {}
for mid, gj in con.execute("SELECT id, genres_json FROM movies WHERE file_path IS NOT NULL"):
    genres = tuple(json.loads(gj)) if gj else ()
    res[mid] = [_map_genre_to_folder(get_priority_genre(genres)), list(genres)]
json.dump(res, open(out, "w"), ensure_ascii=False)
print(len(res), "films")
