"""Automatic copies of the library, and going back to one.

A copy is read through its own connection: it sees the last finished change, never a half-written one, and nobody waits
for it. What counts as worth copying is what the user decided; everything else can be worked out again."""
import hashlib, json, os, shutil, sqlite3, sys, threading, time
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path
import cv2
from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse
import db, jobs, people, reel, rescue
from config import DATA, FACES, PREVIEWS, THUMBS, save_settings, settings
from media import load_photo, save_jpg, taken_from_name
from rescue import NAME, check, count as _count, open_file as _open

router = APIRouter()
DIR, LIVE = rescue.DIR, rescue.LIVE
STALE, EVERY = 20 * 3600, 4 * 3600        # at the start, and while running
AFTER = []          # functions to call when another library was loaded, for modules that remember things from it
state = {"error": None, "second": None}
_lock = threading.RLock()                 # one copy or restore at a time

# Worked out by the program, so a change here alone is no reason for a copy. Tables and media columns that are not
# listed count as the user's own, so something added later is noticed without having to be named here.
DERIVED = {"media", "tracks", "bodies", "media_people", "tags", "outputs", "shots", "steady", "dupe_looks", "dupe_items", "dupe_meta"}
DERIVED_MEDIA = set("""path root name kind size mtime taken w h duration fps codec hdr lat lon status error missing sample_dt human_pct
    max_humans people_pct people_secs n_people rated best_all best_people best_environment turn""".split())


def upgrade():
    """Bring a library made by an earlier version up to date."""
    with db.lock:
        db.schema()
        if not db.one("PRAGMA user_version")["user_version"]:      # older libraries mixed two time zones
            with db.tx() as c:
                for m in db.q("SELECT id,name FROM media"):
                    if t := taken_from_name(m["name"]):
                        c.execute("UPDATE media SET taken=? WHERE id=?", (t, m["id"]))
            db.run("PRAGMA user_version=1")
        if db.one("PRAGMA user_version")["user_version"] < 2:      # an earlier version turned upright shots because someone was lying down
            bad = {r["id"]: r["turn"] for r in db.q("SELECT id,turn FROM media WHERE turn>0")}
            with db.tx() as c:
                for h in db.q("SELECT id,items FROM highlights"):
                    items = json.loads(h["items"] or "[]")
                    for x in items:
                        if x.get("turn") and x["turn"] == bad.get(x.get("media")):
                            x["turn"] = 0
                    c.execute("UPDATE highlights SET items=? WHERE id=?", (json.dumps(items), h["id"]))
                c.execute("UPDATE media SET turn=NULL WHERE turn>0")       # checked again, more carefully, with the next video
            db.run("PRAGMA user_version=2")


# ---------- reading a library file ----------
def decisions(c):
    """A fingerprint of everything the user decided, or None if there is nothing yet."""
    h, n = hashlib.sha256(), 0
    tables = {r[0]: r[1] or "" for r in c.execute("SELECT name,sql FROM sqlite_master WHERE type='table'")}
    virtual = [t for t, s in tables.items() if s.upper().startswith("CREATE VIRTUAL")]
    own = [x[1] for x in c.execute("PRAGMA table_info(media)") if x[1] not in DERIVED_MEDIA]
    todo = [("tracks", "SELECT id,CASE WHEN source='user' THEN person_id END,CASE WHEN source='user' AND sim>=2 THEN 2 END,ignored "
             "FROM tracks WHERE source='user' OR ignored=1 ORDER BY id"),
            ("media", f"SELECT {','.join(own)} FROM media ORDER BY id")]
    for t in sorted(tables):
        if t in DERIVED or t.startswith("sqlite_") or any(t == v or t.startswith(v + "_") for v in virtual):
            continue
        if t in ("people", "rejections", "highlights", "roots") or (
                not any("BLOB" in (x[2] or "").upper() for x in c.execute(f'PRAGMA table_info("{t}")'))
                and c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] <= 50000):
            todo.append((t, f'SELECT * FROM "{t}" ORDER BY 1,2' if t == "rejections" else f'SELECT * FROM "{t}" ORDER BY 1'))
    for t, sql in todo:
        h.update(t.encode())
        for r in c.execute(sql):
            if t == "media" and not any(r[1:]):       # only found by a scan
                continue
            h.update(repr(tuple(r)).encode("utf8", "backslashreplace"))
            n += t != "roots"
    return h.hexdigest() if n else None


# ---------- the copies ----------
def files():
    return rescue.files(DIR)


def make(before=False):
    """Copy, check, and only then give it its name. Returns the new file."""
    with _lock:
        try:
            p = _make(before)
        except Exception as e:
            why = "There is not enough space on the drive" if isinstance(e, OSError) and e.errno == 28 or "full" in str(e) else str(e) or type(e).__name__
            state["error"] = f"{why} ({time.strftime('%H:%M')})"
            raise RuntimeError(f"The backup could not be made. {why}. Older backups are untouched.") from e
        state["error"] = None
        return p


def _make(before):
    DIR.mkdir(exist_ok=True)
    for old in DIR.glob("*.partial*"):
        old.unlink(missing_ok=True)
    if shutil.disk_usage(DIR).free < LIVE.stat().st_size * 1.3 + 50e6:
        raise OSError(28, "There is not enough space on the drive")
    now = time.time()
    tmp = DIR / "library.partial"
    try:
        with closing(_open(LIVE)) as src, closing(sqlite3.connect(tmp)) as dst:
            _copy(src, dst)
            dst.execute("PRAGMA journal_mode=DELETE")      # one file that stands on its own
        with closing(_open(tmp)) as c:
            check(c)
        base = f"library-{time.strftime('%Y-%m-%d_%H%M', time.localtime(now))}"
        names = [f"{base}{'' if i == 1 else f'-{i}'}{'-before-restore' if before else ''}.db" for i in range(1, 100)]
        out = next(DIR / n for n in names if not (DIR / n).exists())
        for i in range(10):
            try:
                os.rename(tmp, out)
                break
            except PermissionError:      # a virus scanner is reading it
                if i == 9:
                    raise
                time.sleep(0.5)
        return out
    finally:
        for old in DIR.glob("*.partial*"):
            try:
                old.unlink()
            except OSError:
                pass


def _copy(src, dst):
    end = time.monotonic() + 60

    def progress(status, left, total):
        if left and time.monotonic() > end:       # another program holds the file
            raise RuntimeError("The library file is in use by another program")
    src.backup(dst, pages=-1, progress=progress, sleep=0.1)


def keep(fs, new):
    """Which copies stay: all of the last day, the last of each of 7 days, the last of each of 8 weeks, and for a week
    the ones saved before a restore. Copies dated after the new one (a wrong clock) are left alone."""
    out = {f["name"] for f in fs if f["time"] > new["time"] - 86400 or (f["before"] and f["time"] > new["time"] - 7 * 86400)}
    days, weeks = {}, {}
    for f in fs:
        if f["time"] <= new["time"]:
            d = datetime.fromtimestamp(f["time"])
            days.setdefault(d.date(), f["name"])
            weeks.setdefault(d.isocalendar()[:2], f["name"])
    return out | set(list(days.values())[:7]) | set(list(weeks.values())[:8]) | {new["name"]}


def prune(new, folder=DIR):
    """Only ever called with a copy that was just made and checked."""
    fs = rescue.files(folder)
    mine = next((f for f in fs if f["name"] == new.name), None)
    if not mine:
        return
    stay = keep(fs, mine)
    for f in fs:
        if f["name"] not in stay:
            try:
                f["path"].unlink()
            except OSError as e:
                print("Could not remove an old backup:", e)


# ---------- the second folder, on another drive ----------
def second():
    d = settings()["backup_dir"]
    return Path(d) if d else None


def mirror():
    """Bring the newest copy to the second folder too. A drive that is not plugged in is no reason to fail: it is tried again."""
    d, mine = second(), files()
    if not d or not mine:
        return
    with _lock:
        try:
            if not d.parent.is_dir():
                raise OSError(f"{d.parent} cannot be reached. Is the drive plugged in?")
            d.mkdir(exist_ok=True)
            f = max(mine, key=lambda f: f["time"])
            out = d / f["name"]
            if not (out.exists() and out.stat().st_size == f["size"]):
                tmp = d / "library.partial"
                try:
                    if shutil.disk_usage(d).free < f["size"] * 1.1 + 20e6:
                        raise OSError(28, "There is not enough space on that drive")
                    shutil.copyfile(f["path"], tmp)
                    with closing(_open(tmp)) as c:
                        check(c)
                    os.replace(tmp, out)
                finally:
                    tmp.unlink(missing_ok=True)
                prune(out, d)
            state["second"] = None
        except (OSError, sqlite3.Error, ValueError) as e:
            state["second"] = (e.strerror if isinstance(e, OSError) and e.errno else None) or str(e) or type(e).__name__


def far():
    """What the second folder holds that the first does not, for a new drive or a new PC."""
    d = second()
    if not d:
        return []
    have = {f["name"] for f in files()}
    try:
        return [f for f in rescue.files(d) if f["name"] not in have]
    except OSError:
        return []


def changed():
    """Did the user decide anything since the last usable copy?"""
    with closing(_open(LIVE)) as c:
        now = decisions(c)
    if now is None:
        return False
    for f in files():
        try:
            with closing(_open(f["path"])) as c:
                return decisions(c) != now
        except (sqlite3.Error, ValueError):
            continue
    return True


def auto(age):
    """A copy, if the last one is older than this and something changed."""
    with _lock:
        now = time.time()
        last = max((f["time"] for f in files() if f["time"] <= now + 60), default=0)
        if now - last > age and changed():
            prune(make())
            return True


def first():
    """Called before something that drops names for good: the last copy can be hours old. Stops it if no copy can be made."""
    auto(0)


def start():
    def loop():
        time.sleep(15)      # let the window load first
        age = STALE
        while True:
            try:
                auto(age)
                mirror()
            except Exception as e:
                print("Automatic backup:", e)
                state["error"] = state["error"] or str(e)
            time.sleep(EVERY)
            age = EVERY - 600
    threading.Thread(target=loop, daemon=True).start()


# ---------- going back ----------
def _stale(old, cur, made):
    """Pictures on disk are named by id, and an id can have gone to another face or file since the copy was made.
    Returns the ids in the old library whose picture is missing or belongs to something else. Without a current library to
    compare with, only the age of the pictures counts."""
    with closing(_open(cur or old)) as c:
        c.execute("ATTACH ? AS old", (str(old),))
        tracks = [r[0] for r in c.execute("SELECT id FROM old.tracks")]
        media = [r[0] for r in c.execute("SELECT id FROM old.media WHERE status='done'")]
        every = {r[0] for r in c.execute("SELECT id FROM old.media")}
        # an id that has another face now is wrong for certain; an id that is gone is right if the picture is older than the copy
        now_t, now_m = ({r[0] for r in c.execute(f"SELECT id FROM main.{t}")} for t in ("tracks", "media"))
        same_t = {r[0] for r in c.execute("SELECT o.id FROM old.tracks o JOIN main.tracks n ON n.id=o.id AND n.emb IS o.emb AND n.times IS o.times")}
        same_m = {r[0] for r in c.execute("SELECT o.id FROM old.media o JOIN main.media n ON n.id=o.id AND n.path IS o.path")}
        try:
            reels = {r[0] for r in c.execute("SELECT o.id FROM old.highlights o JOIN main.highlights n ON n.id=o.id AND n.created IS o.created")}
        except sqlite3.OperationalError:       # made before there were highlights
            reels = set()
        if not cur:
            now_t = now_m = same_t = same_m = reels = set()

    def wrong(folder, ids, now, same):
        out = []
        for i in ids:
            try:
                if ((folder / f"{i}.jpg").stat().st_mtime > made or i in now) and i not in same:
                    out.append(i)
            except OSError:
                out.append(i)
        return out
    return wrong(FACES, tracks, now_t, same_t), wrong(THUMBS, media, now_m, same_m), every & same_m, reels


def _clean(faces, thumbs, media, reels):
    """A picture of the wrong person is worse than none: the user names faces by them."""
    gone = [FACES / f"{i}.jpg" for i in faces] + [THUMBS / f"{i}.jpg" for i in thumbs]
    for folder, sep in ((PREVIEWS, "."), (DATA / "shots", "_")):        # made again when needed
        gone += [p for p in folder.glob("*") if not (p.name.split(sep)[0].isdigit() and int(p.name.split(sep)[0]) in media)]
    gone += [p for p in (DATA / "drafts").glob("*.mp4") if not (p.stem.isdigit() and int(p.stem) in reels)]
    left = 0
    for p in gone:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            left += 1
    if left:
        print(left, "old pictures could not be removed")


def _crop(img, x, y, w, h):
    """The same cut as FaceTrack makes during a scan."""
    H, W = img.shape[:2]
    x, y, w, h = x * W, y * H, w * W, h * H
    cx, cy, s = x + w / 2, y + h / 2, max(w, h) / 2 + h * 0.45
    return img[int(max(0, cy - s)):int(min(H, cy + s)), int(max(0, cx - s)):int(min(W, cx + s))]


def repair(job, faces, thumbs):
    """Make the missing pictures again from the originals."""
    todo = defaultdict(lambda: {"faces": [], "thumb": False})
    want = set(faces)
    for r in db.q("SELECT id,media_id,times FROM tracks"):
        if r["id"] in want:
            todo[r["media_id"]]["faces"].append((r["id"], max(json.loads(r["times"]), key=lambda t: t[4])))
    for i in thumbs:
        todo[i]["thumb"] = True
    rows = {m["id"]: m for m in db.q("SELECT id,path,name,kind,duration FROM media")}
    job.begin("Making face pictures again", len(todo))

    def one(i):
        m, d = rows[i], todo[i]
        if job.cancelled():
            return
        job.note(i, m["name"])
        try:
            at = defaultdict(list)
            for t, box in d["faces"]:
                at[box[0]].append((t, box))
            photo = load_photo(m["path"])[0] if m["kind"] == "photo" else None
            pic = lambda t: photo if photo is not None else cv2.cvtColor(reel.still(m, t, side=1280), cv2.COLOR_RGB2BGR)
            if d["thumb"]:
                save_jpg(THUMBS / f"{i}.jpg", pic((m["duration"] or 0) / 3), 480, 82)
            for t, fs in at.items():
                img = pic(t)
                for f, box in fs:
                    if db.one("SELECT 1 FROM tracks WHERE id=? AND media_id=?", (f, i)):      # not scanned again meanwhile
                        save_jpg(FACES / f"{f}.jpg", _crop(img, *box[1:]), 200, 88)
            job.step()
        except Exception as e:
            job.problem(m["name"], e if os.path.exists(m["path"]) else "The original file was not found, so its pictures stay empty")
            job.step(ok=False)
        job.note(i)
    jobs.run_parallel([(3, list(todo), one)])


def _repair(stale):
    if stale[0] or stale[1]:
        try:
            jobs.start("repair", "Make face pictures again", lambda j: repair(j, stale[0], stale[1]))
        except RuntimeError as e:
            print("After the restore:", e)


def after_rescue():
    """A backup took the place of a damaged library during this start. Its pictures need the same care."""
    if rescue.used:
        stale = _stale(rescue.used["path"], None, rescue.made(rescue.used))
        _clean(*stale)
        _repair(stale)


def restore(name):
    path = DIR / name
    if NAME.fullmatch(name) and not path.is_file() and (f := next((f for f in far() if f["name"] == name), None)):
        DIR.mkdir(exist_ok=True)
        tmp = DIR / "library.partial"
        try:
            shutil.copyfile(f["path"], tmp)
            shutil.copystat(f["path"], tmp)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    if not NAME.fullmatch(name) or not path.is_file():
        raise ValueError("That backup is no longer there")
    # jobs._lock: no job may start meanwhile. people._lock: matching in progress would write its results into the wrong library
    with _lock, jobs._lock, people._lock:
        if any(j.state == "running" for j in jobs.jobs.values()):
            raise RuntimeError("Wait for the running job to finish first, or stop it")
        with closing(_open(path)) as c:
            check(c)
        made = rescue.made(next(f for f in files() if f["name"] == name))
        if people._timer:
            people._timer.cancel()
            people._timer = None
        with db.lock:       # from here on nobody can change what the safety copy holds
            try:
                safe = make(before=True)
            except RuntimeError as e:
                if not isinstance(e.__cause__, ValueError):
                    raise
                safe = None       # the library itself is damaged, which is when a backup is needed most: keep the file as it is
                away = DATA / "damaged" / time.strftime("%Y-%m-%d_%H%M%S")
                away.mkdir(parents=True)
                for p in (LIVE, *rescue._sides()):
                    if p.exists():
                        shutil.copyfile(p, away / p.name)
            stale = _stale(path, safe, made)
            try:
                _load(path)
                upgrade()
            except Exception:
                if safe:
                    _load(safe)
                    upgrade()
                raise
            people._undo.clear()        # those answers belong to the other library
            _clean(*stale)
    out = {"saved": safe.name if safe else None, "pictures": len(stale[0])}
    if safe:
        prune(safe)
    else:
        state["error"] = None
    for f in (people.refresh, *AFTER):
        try:
            f()
        except Exception as e:
            print("After the restore:", e)
    _repair(stale)
    with db.lock:
        return {**out, **_count(db.con)}


def _load(path):
    with closing(_open(path)) as src:
        _copy(src, db.con)


# ---------- web ----------
_seen = {}


def listing():
    out = []
    other = far()
    away = {f["name"] for f in other}
    for f in sorted(files() + other, key=lambda f: -f["time"]):
        key = (f["name"], f["size"], f["path"].stat().st_mtime)
        if key not in _seen:
            try:
                with closing(_open(f["path"])) as c:
                    _seen[key] = _count(c)
            except (sqlite3.Error, ValueError):
                _seen[key] = {"damaged": True}
        out.append({k: f[k] for k in ("name", "time", "size", "before")} | {"second": f["name"] in away} | _seen[key])
    return out


@router.get("/api/backups")
def backups():
    with db.lock:
        now = _count(db.con)
    d = second()
    return {"items": listing(), "now": now, "error": state["error"], "folder": str(d) if d else "", "second_error": state["second"],
            "same_drive": bool(d) and os.path.splitdrive(d)[0].lower() == os.path.splitdrive(DIR)[0].lower() and _dev(d) == _dev(DIR)}


def _dev(p):
    while not p.exists() and p != p.parent:
        p = p.parent
    try:
        return p.stat().st_dev
    except OSError:
        return None


@router.post("/api/backups/second")
def set_second(b: dict = Body()):
    """Where the second copy goes. It gets a folder of its own, so that only TripSorter's files are ever tidied up there."""
    p = str(b.get("path") or "").strip().strip('"').strip()
    if not p:
        save_settings({}, backup_dir="")
        state["second"] = None
        return {}
    p = Path(os.path.abspath(p))
    if not p.is_dir():
        raise ValueError("That folder does not exist")
    inside = lambda a, c: os.path.normcase(a) == os.path.normcase(c) or os.path.normcase(str(a)).startswith(os.path.normcase(str(c)).rstrip(os.sep) + os.sep)
    if inside(p, DATA):
        raise ValueError("Choose a folder outside TripSorter, best on another drive")
    if any(inside(p, r["path"]) for r in db.q("SELECT path FROM roots")):
        raise ValueError("Choose a folder outside your trip folder")
    d = p if p.name == "TripSorter backups" else p / "TripSorter backups"
    save_settings({}, backup_dir=d)
    if not files() and db.one("SELECT 1 FROM people"):
        make()
    mirror()
    if state["second"]:
        why = state["second"]
        save_settings({}, backup_dir="")
        state["second"] = None
        raise RuntimeError(f"That folder cannot be used. {why}")
    return {"folder": str(d)}


@router.post("/api/backups/make")
def make_now(b: dict = Body()):
    p = make()
    prune(p)
    mirror()
    return {"name": p.name, "second_error": state["second"]}


@router.post("/api/backups/restore")
def restore_now(b: dict = Body()):
    # pictures keep their address but may show someone else now, so the browser must forget them
    return JSONResponse(restore(str(b.get("name"))), headers={"Clear-Site-Data": '"cache"'})


@router.post("/api/backups/show")
def show(b: dict = Body()):
    DIR.mkdir(exist_ok=True)
    if sys.platform == "win32":
        os.startfile(DIR)
    return {}
