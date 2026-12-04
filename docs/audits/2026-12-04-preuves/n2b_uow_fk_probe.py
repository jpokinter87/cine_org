import tempfile, os
from sqlmodel import Session, SQLModel, create_engine, select
from sqlalchemy import event
from src.infrastructure.persistence import database
from src.infrastructure.persistence.models import MovieModel, MoviePartModel, SeriesModel, EpisodeModel

d = tempfile.mkdtemp()
eng = create_engine(f"sqlite:///{d}/t.db")
event.listen(eng, "connect", database._register_sqlite_udfs)
SQLModel.metadata.create_all(eng)
with Session(eng) as s:
    m = MovieModel(title="X", year=2000); s.add(m); s.commit(); s.refresh(m)
    p = MoviePartModel(movie_id=m.id, part_number=2, file_path="/a"); s.add(p); s.commit()
    print("fk:", s.exec(__import__("sqlalchemy").text("PRAGMA foreign_keys")).one())
# ordre delete.py : partie puis film dans le même flush
with Session(eng) as s:
    m = s.get(MovieModel, 1); p = s.exec(select(MoviePartModel)).one()
    s.delete(p); s.delete(m)
    try: s.commit(); print("delete part+movie: OK")
    except Exception as e: print("delete part+movie:", type(e).__name__, str(e)[:80])
with Session(eng) as s:
    m = MovieModel(title="Y", year=2000); s.add(m); s.commit(); s.refresh(m)
    s.add(MoviePartModel(movie_id=m.id, part_number=2, file_path="/b")); s.commit()
    s.delete(m)
    try: s.commit(); print("delete movie avec partie:", "OK")
    except Exception as e: print("delete movie avec partie:", type(e).__name__, str(e)[:80])
