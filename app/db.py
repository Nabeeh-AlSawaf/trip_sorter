"""SQLite storage. One shared connection guarded by a lock."""
import sqlite3, threading
from contextlib import contextmanager
from config import DATA

lock = threading.RLock()
con = sqlite3.connect(DATA / "library.db", check_same_thread=False, isolation_level=None)
con.row_factory = sqlite3.Row


def schema():
    """Create what is missing. Also run after an older backup was loaded."""
    con.executescript("""
PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS roots(path TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS media(
  id INTEGER PRIMARY KEY, path TEXT UNIQUE, root TEXT, name TEXT, kind TEXT, size INTEGER, mtime REAL,
  taken REAL, w INTEGER, h INTEGER, duration REAL DEFAULT 0, fps REAL, codec TEXT, hdr INTEGER DEFAULT 0,
  lat REAL, lon REAL, status TEXT DEFAULT 'new', error TEXT, missing INTEGER DEFAULT 0,
  sample_dt REAL, human_pct REAL DEFAULT 0, max_humans INTEGER DEFAULT 0,
  people_pct REAL DEFAULT 0, people_secs REAL DEFAULT 0, n_people INTEGER DEFAULT 0, override TEXT);
CREATE INDEX IF NOT EXISTS media_taken ON media(taken);
CREATE TABLE IF NOT EXISTS people(id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, cover INTEGER);
CREATE TABLE IF NOT EXISTS tracks(
  id INTEGER PRIMARY KEY, media_id INTEGER REFERENCES media(id) ON DELETE CASCADE,
  emb BLOB, quality REAL, size REAL, times TEXT, person_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
  source TEXT, sim REAL, cluster INTEGER, ignored INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS tracks_media ON tracks(media_id);
CREATE INDEX IF NOT EXISTS tracks_person ON tracks(person_id);
CREATE TABLE IF NOT EXISTS bodies(
  media_id INTEGER REFERENCES media(id) ON DELETE CASCADE, times TEXT, faces TEXT);
CREATE INDEX IF NOT EXISTS bodies_media ON bodies(media_id);
CREATE TABLE IF NOT EXISTS rejections(track_id INTEGER REFERENCES tracks(id) ON DELETE CASCADE,
  person_id INTEGER REFERENCES people(id) ON DELETE CASCADE, PRIMARY KEY(track_id, person_id));
CREATE TABLE IF NOT EXISTS media_people(media_id INTEGER REFERENCES media(id) ON DELETE CASCADE,
  person_id INTEGER REFERENCES people(id) ON DELETE CASCADE, secs REAL, pct REAL, segments TEXT,
  PRIMARY KEY(media_id, person_id));
CREATE INDEX IF NOT EXISTS mp_person ON media_people(person_id);
CREATE TABLE IF NOT EXISTS tags(media_id INTEGER REFERENCES media(id) ON DELETE CASCADE, label TEXT, pct REAL,
  PRIMARY KEY(media_id, label));
CREATE TABLE IF NOT EXISTS outputs(media_id INTEGER REFERENCES media(id) ON DELETE CASCADE, key TEXT, path TEXT,
  before INTEGER, after INTEGER, note TEXT, PRIMARY KEY(media_id, key));
CREATE INDEX IF NOT EXISTS tags_label ON tags(label);
""")

    con.executescript("""
CREATE TABLE IF NOT EXISTS shots(id INTEGER PRIMARY KEY, media_id INTEGER REFERENCES media(id) ON DELETE CASCADE,
  t REAL, good REAL, junk REAL, sharp REAL, light REAL, scene TEXT, emb BLOB);
CREATE INDEX IF NOT EXISTS shots_media ON shots(media_id);
CREATE TABLE IF NOT EXISTS steady(media_id INTEGER REFERENCES media(id) ON DELETE CASCADE, t REAL, start REAL, shake REAL,
  PRIMARY KEY(media_id, t));
CREATE TABLE IF NOT EXISTS highlights(id INTEGER PRIMARY KEY, name TEXT, opts TEXT, items TEXT, rejected TEXT DEFAULT '[]',
  created REAL, file TEXT);
""")
    _have = {r["name"] for r in con.execute("PRAGMA table_info(media)")}
    for _c in ("rated INTEGER DEFAULT 0", "best_all INTEGER", "best_people INTEGER", "best_environment INTEGER", "turn INTEGER", "fav INTEGER DEFAULT 0"):
        if _c.split()[0] not in _have:
            con.execute(f"ALTER TABLE media ADD COLUMN {_c}")
    _have = {r["name"] for r in con.execute("PRAGMA table_info(tracks)")}
    for _c in ("guess INTEGER", "guess_sim REAL", "unclear INTEGER DEFAULT 0"):     # libraries made by earlier versions
        if _c.split()[0] not in _have:
            con.execute(f"ALTER TABLE tracks ADD COLUMN {_c}")


schema()


def q(sql, args=()):
    with lock:
        return [dict(r) for r in con.execute(sql, args).fetchall()]


def one(sql, args=()):
    r = q(sql, args)
    return r[0] if r else None


def run(sql, args=()):
    with lock:
        return con.execute(sql, args).lastrowid


@contextmanager
def tx():
    with lock:
        con.execute("BEGIN")
        try:
            yield con
        except BaseException:
            con.execute("ROLLBACK")
            raise
        con.execute("COMMIT")
