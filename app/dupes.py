"""Duplicate and burst cleanup: finds near-identical shots and moves the ones the user agrees to into a review folder.

The only part of TripSorter that moves originals. Nothing here ever deletes, overwrites or copies a file: every change is
one rename on the same drive, written down in `set_aside` before it happens so that it can be repaired and undone."""
import errno, hashlib, json, os, re, subprocess, sys, threading, time
from collections import OrderedDict, defaultdict
import cv2, numpy as np
from fastapi import APIRouter, Body
import db, jobs
from config import DATA, MARKER, THUMBS

router = APIRouter()
SUFFIX = "set aside by TripSorter"
LOG = DATA / "set_aside.jsonl"      # a second record of moved files, outside the library: restoring an old copy must not forget them


def schema():
    db.con.executescript("""
CREATE TABLE IF NOT EXISTS dupe_looks(media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
  size INTEGER, mtime REAL, turn INTEGER, hash BLOB, sha TEXT);
CREATE TABLE IF NOT EXISTS dupe_items(media_id INTEGER PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
  grp INTEGER, keep INTEGER, chosen INTEGER DEFAULT 0, reason TEXT);
CREATE TABLE IF NOT EXISTS dupe_ok(a INTEGER REFERENCES media(id) ON DELETE CASCADE,
  b INTEGER REFERENCES media(id) ON DELETE CASCADE, PRIMARY KEY(a, b));
CREATE TABLE IF NOT EXISTS dupe_meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS set_aside(id INTEGER PRIMARY KEY, media_id INTEGER, batch INTEGER, root TEXT, folder TEXT,
  from_path TEXT, to_path TEXT, size INTEGER, mtime REAL, time REAL, state TEXT);
""")      # set_aside does not refer to media on purpose: files can be put back even after their folder left the library


schema()

# Limits per strictness step, measured on altered library pictures (copies, edits, camera movement, other people in the same
# place). minutes apart; CLIP likeness; differing bits of 512; worst mismatch of any part of the picture once both are lined
# up; how far they had to be moved to line up. The last two are what tells another person or pose from the same shot.
LEVELS = {"strict": (1, .94, 60, .05, .035), "balanced": (3, .90, 160, .10, .07), "loose": (5, .85, 215, .16, .10)}
UNRATED = (1, None, 40, .04, .03)
N = 96


def meta(key, value=None):
    if value is not None:
        db.run("INSERT OR REPLACE INTO dupe_meta VALUES(?,?)", (key, str(value)))
        return value
    r = db.one("SELECT value FROM dupe_meta WHERE key=?", (key,))
    return r["value"] if r else None


def level():
    v = meta("level")
    return v if v in LEVELS else "balanced"


def has_fav():
    return any(r["name"] == "fav" for r in db.q("PRAGMA table_info(media)"))


def busy(but=()):
    """The title of a running job. All of them read files, which Windows then refuses to move."""
    return next((j.title for j in list(jobs.jobs.values()) if j.state == "running" and j not in but), None)


def guard():
    """Called before a scan, export or render starts."""
    if any(j.kind == "setaside" and j.state == "running" for j in list(jobs.jobs.values())):
        raise RuntimeError("Files are being moved right now. Try again in a moment")


# ---------- looking at files ----------
def fs(p):
    """Windows needs a prefix for paths of 260 characters and more."""
    if sys.platform != "win32" or p.startswith("\\\\?\\"):
        return p
    p = os.path.abspath(p)
    return "\\\\?\\UNC\\" + p[2:] if p.startswith("\\\\") else "\\\\?\\" + p


def sha(path, job=None):
    h = hashlib.sha256()
    with open(fs(path), "rb") as f:
        while b := f.read(1 << 22):
            h.update(b)
            if job and job.cancelled():
                return None
    return h.hexdigest()


def upright(i, turn):
    t = cv2.imdecode(np.fromfile(THUMBS / f"{i}.jpg", np.uint8), cv2.IMREAD_GRAYSCALE)
    if t is None:
        raise ValueError("The small picture could not be read")
    return np.rot90(t, -((turn or 0) // 90)).copy()


def dhash(g, n=16):
    a = cv2.resize(g, (n + 1, n), interpolation=cv2.INTER_AREA).astype(np.int16)
    b = cv2.resize(g, (n, n + 1), interpolation=cv2.INTER_AREA).astype(np.int16)
    return np.packbits(np.r_[(a[:, 1:] > a[:, :-1]).ravel(), (b[1:] > b[:-1]).ravel()]).tobytes()


def plain(g):
    """Small, with light and contrast evened out, so that only the content is compared."""
    blur = lambda x, s: cv2.GaussianBlur(x, (0, 0), s)
    g = blur(cv2.resize(g, (N, N), interpolation=cv2.INTER_AREA).astype(np.float32), 1)
    m = blur(g, 12)
    return (g - m) / (np.sqrt(blur((g - m) ** 2, 12)) + 6)


def line_up(A, B):
    """Fit B onto A. Returns the mismatch of the worst part of the picture (0 same, 1 unrelated) and the movement needed."""
    M = np.eye(2, 3, dtype=np.float32)
    try:
        _, M = cv2.findTransformECC(A, B, M, cv2.MOTION_AFFINE, (3, 40, 1e-4), None, 5)
    except cv2.error:
        return 9.0, 9.0
    if not np.isfinite(M).all():
        return 9.0, 9.0
    k, warp = (15, 15), lambda x: cv2.warpAffine(x, M, (N, N), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)
    V = (warp(np.ones((N, N), np.float32)) > .99).astype(np.float32)
    share = cv2.blur(V, k)
    if (share > .7).mean() < .5:
        return 9.0, 9.0
    W, avg = warp(B), lambda x: cv2.blur(x * V, k) / (share + 1e-6)
    a, b = avg(A), avg(W)
    d = 1 - (2 * (avg(A * W) - a * b) + .15) / (avg(A * A) - a * a + avg(W * W) - b * b + .15)
    corners = np.array([[0, 0, 1], [N, 0, 1], [0, N, 1], [N, N, 1]], np.float32)
    return float(d[share > .7].max()), float(np.linalg.norm(corners @ M.T - corners[:, :2], axis=1).max() / N)


class Pairs:
    """Compares two photos. Remembers results, so changing the strictness is quick."""
    seen, l = OrderedDict(), threading.Lock()

    def __init__(self):
        self.looks = OrderedDict()

    def look(self, m):
        if m["id"] not in self.looks:
            self.looks[m["id"]] = plain(upright(m["id"], m["turn"]))
            if len(self.looks) > 500:
                self.looks.popitem(last=False)
        return self.looks[m["id"]]

    def fit(self, a, b):
        key = tuple((m["id"], m["size"], m["mtime"], m["turn"] or 0) for m in (a, b))
        with self.l:
            r = self.seen.get(key)
        if r is None:
            A, B = self.look(a), self.look(b)
            r = min(line_up(A, B), line_up(B, A))
            with self.l:
                self.seen[key] = r
                if len(self.seen) > 200_000:
                    self.seen.popitem(last=False)
        return r


def others(F, G):
    """True if someone else's face is where a face was."""
    for f in F:
        for g in G:
            if abs(f["x"] - g["x"]) + abs(f["y"] - g["y"]) < .15:
                if float(f["emb"] @ g["emb"]) < .2 or (f["who"] and g["who"] and f["who"] != g["who"]):
                    if not any(float(f["emb"] @ o["emb"]) > .4 for o in G):
                        return True
    return False


def faces(ids):
    out = defaultdict(list)
    for r in db.q("SELECT media_id,emb,quality,size,times,person_id FROM tracks WHERE quality>0.35 AND size>0.03"):
        if r["media_id"] in ids:
            t = json.loads(r["times"])[0]
            out[r["media_id"]].append({"emb": np.frombuffer(r["emb"], np.float16).astype(np.float32), "who": r["person_id"],
                                       "x": t[1] + t[3] / 2, "y": t[2] + t[4] / 2, "size": r["size"], "q": r["quality"]})
    return out


# ---------- finding ----------
def cluster(pairs):
    """Complete linkage: two groups join only if every shot in one matches every shot in the other, so chains cannot drift."""
    grp = {}
    for _, a, b in sorted((d, *k) for k, d in pairs.items()):
        A, B = grp.setdefault(a, [a]), grp.setdefault(b, [b])
        if A is not B and all((min(x, y), max(x, y)) in pairs for x in A for y in B):
            A += B
            for y in B:
                grp[y] = A
    return [g for g in {id(g): g for g in grp.values()}.values() if len(g) > 1]


def signature():
    r = db.one("SELECT COUNT(*) a,COALESCE(MAX(id),0) b,COALESCE(SUM(rated),0) c,COALESCE(SUM(size),0) d,COALESCE(SUM(turn),0) e,"
               "SUM(status='done') f FROM media WHERE missing=0")
    return "-".join(str(v) for v in r.values())


def find(job):
    repair()
    sig, lv = signature(), level()
    M = {m["id"]: m for m in db.q("SELECT * FROM media WHERE missing=0")}
    have = {r["media_id"]: r for r in db.q("SELECT * FROM dupe_looks")}
    old = lambda m: (r := have.get(m["id"])) and r["size"] == m["size"] and r["mtime"] == m["mtime"] and r

    def store(m, **new):
        r = {"hash": None, "sha": None, "turn": None, **(old(m) or {}), **new}
        have[m["id"]] = {**r, "size": m["size"], "mtime": m["mtime"]}
        db.run("INSERT OR REPLACE INTO dupe_looks VALUES(?,?,?,?,?,?)", (m["id"], m["size"], m["mtime"], r["turn"], r["hash"], r["sha"]))

    # exact copies: only files of equal size can be equal
    sizes = defaultdict(list)
    for m in M.values():
        if m["size"]:
            sizes[m["size"]].append(m)
    todo = [m for v in sizes.values() if len(v) > 1 for m in v]
    fresh = [m for m in todo if not (old(m) or {}).get("sha")]
    job.begin("Looking for exact copies", len(fresh), sum(m["size"] for m in fresh))
    for m in fresh:
        if job.cancelled():
            return
        job.note(m["id"], m["name"])
        ok = True
        try:
            st = os.stat(fs(m["path"]))
            if st.st_size != m["size"] or abs(st.st_mtime - m["mtime"]) > 2:
                raise ValueError("Changed since the last scan. Press Refresh first")
            h = sha(m["path"], job)
            if h:
                store(m, sha=h)
        except (OSError, ValueError) as e:
            ok = False
            job.problem(m["name"], e)
        job.note(m["id"])
        job.step(m["size"], ok)
    same = defaultdict(list)
    for m in sorted(todo, key=lambda m: m["id"]):
        r = old(m)
        if r and r["sha"]:
            try:       # two names for the same data on disk (a linked export, for example) are not two copies
                st = os.stat(fs(m["path"]))
            except OSError:
                continue
            if st.st_ino and any((st.st_dev, st.st_ino) == i for _, i in same[r["sha"]]):
                continue
            same[r["sha"]].append((m["id"], (st.st_dev, st.st_ino)))
    twins = {v[0][0]: [i for i, _ in v] for v in same.values() if len(v) > 1}
    copies = {i for v in twins.values() for i in v[1:]}

    # near-identical photos: each set of exact copies takes part once
    P = [m for m in M.values() if m["kind"] == "photo" and m["status"] == "done" and m["id"] not in copies]
    P.sort(key=lambda m: (m["taken"] or m["mtime"], m["id"]))
    job.begin("Looking at photos", len(P))
    H = []
    for m in P:
        if job.cancelled():
            return
        r = old(m)
        if not r or not r["hash"] or (r["turn"] or 0) != (m["turn"] or 0):
            try:
                store(m, hash=dhash(upright(m["id"], m["turn"])), turn=m["turn"] or 0)
            except (OSError, ValueError, cv2.error) as e:
                job.problem(m["name"], e)
        H.append(old(m) and old(m)["hash"])
        job.step()
    ok = [i for i, h in enumerate(H) if h]
    P = [P[i] for i in ok]
    X = np.unpackbits(np.frombuffer(b"".join(H[i] for i in ok), np.uint8)).reshape(-1, 512).astype(np.float32) * 2 - 1
    at = np.array([m["taken"] or m["mtime"] for m in P], float)
    E = {r["media_id"]: np.frombuffer(r["emb"], np.float16).astype(np.float32)
         for r in db.q("SELECT s.media_id,s.emb FROM shots s JOIN media m ON m.id=s.media_id WHERE m.kind='photo' AND m.rated=1")}
    F, cmp, pairs = faces({m["id"] for m in P}), Pairs(), {}
    job.begin("Comparing shots taken close together", len(P))
    for i, a in enumerate(P):
        if job.cancelled():
            return
        job.step()
        hi = np.searchsorted(at, at[i] + LEVELS[lv][0] * 60, "right")
        if hi <= i + 1:
            continue
        bits = (512 - X[i + 1:hi] @ X[i]) / 2
        for j in np.flatnonzero(bits <= LEVELS[lv][2]):
            b = P[i + 1 + j]
            # the rating saw both pictures as they lie on disk, so it can only compare two that lie the same way
            rated = a["id"] in E and b["id"] in E and (a["turn"] or 0) == (b["turn"] or 0)
            mins, clip, lim, worst, shift = LEVELS[lv] if rated else UNRATED
            if bits[j] > lim or at[i + 1 + j] - at[i] > mins * 60 or (rated and float(E[a["id"]] @ E[b["id"]]) < clip):
                continue
            if others(F[a["id"]], F[b["id"]]):
                continue
            w, s = cmp.fit(a, b)
            if w <= worst and s <= shift:
                pairs[min(a["id"], b["id"]), max(a["id"], b["id"])] = w + s
    groups = [[t for i in g for t in twins.pop(i, [i])] for g in cluster(pairs)] + list(twins.values())
    save(groups, M, F, have)
    meta("sig", sig); meta("ran", time.time()); meta("found_with", lv)
    job.result["groups"] = len(groups)
    job.phase = "Finished"


COPY = re.compile(r"\(\d+\)|\bcopy\b|\bcopie\b|\bkopie\b|-WA\d+|edited|_edit|~\d", re.I)


def suggest(ms, F, extra):
    """Which one to keep, and why in a few plain words."""
    exact = len({x["sha"] or m["id"] for m, x in ms}) == 1
    top = lambda v: [x / max(max(v), 1e-9) for x in v]
    n = len(ms)
    cols = [("Has your names", 3 if exact else .6, top([extra["mine"].get(m["id"], 0) for m, _ in ms])),
            ("Used in your video", 1.5 if exact else .4, [float(m["id"] in extra["used"]) for m, _ in ms]),
            ("Original file", .5, [0. if COPY.search(m["name"]) else 1. for m, _ in ms])]
    if not exact:
        who = [{f["who"] for f in F[m["id"]] if f["who"]} for m, _ in ms]
        good = [extra["good"].get(m["id"], -.2) for m, _ in ms]
        px = [(m["w"] or 0) * (m["h"] or 0) for m, _ in ms]
        cols += [("Most faces", .9, top([len(w) for w in who])),
                 ("Clearest faces", .5, top([sum(f["q"] * f["size"] for f in F[m["id"]]) for m, _ in ms])),
                 ("Sharpest", 1., top([extra["sharp"].get(m["id"], 0) for m, _ in ms])),
                 ("Best looking", .4, [(g - min(good)) / max(max(good) - min(good), .02) for g in good]),
                 ("Highest resolution", 1., top(px)),
                 ("Largest file", .25, top([m["size"] for m, _ in ms]))]
    score = [sum(w * c[i] for _, w, c in cols) for i in range(n)]
    # equal: the first one taken, in the shallowest folder, with the shortest name
    k = min(range(n), key=lambda i: (-round(score[i], 3), ms[i][0]["taken"] or 0, ms[i][0]["path"].count(os.sep), len(ms[i][0]["name"]), ms[i][0]["id"]))
    lead, why = max((w * (c[k] - (sum(c) - c[k]) / (n - 1)), t) for t, w, c in cols)
    return ms[k][0]["id"], why if lead > .02 else "All the same, this is the first" if exact else "Taken first"


def save(groups, M, F, looks):
    extra = {"mine": {r["m"]: r["n"] for r in db.q("SELECT media_id m,COUNT(*) n FROM tracks WHERE source='user' AND person_id IS NOT NULL GROUP BY 1")},
             "used": set(), "sharp": {}, "good": {}}
    for h in db.q("SELECT items FROM highlights"):
        extra["used"] |= {i.get("media") for i in json.loads(h["items"] or "[]")}
    for r in db.q("SELECT media_id,MAX(sharp/(light+0.1)) s,MAX(good) g FROM shots GROUP BY media_id"):      # a brighter copy is not a sharper one
        extra["sharp"][r["media_id"]], extra["good"][r["media_id"]] = r["s"], r["g"]
    fine = {(r["a"], r["b"]) for r in db.q("SELECT a,b FROM dupe_ok")}
    chose = {r["media_id"]: r["keep"] for r in db.q("SELECT media_id,keep FROM dupe_items WHERE chosen=1")}
    rows = []
    for g in groups:
        g = sorted(g, key=lambda i: (M[i]["taken"] or 0, i))
        ok = [i for i in g if any((min(i, j), max(i, j)) in fine for j in g if j != i)]
        if all((min(i, j), max(i, j)) in fine for i in g for j in g if i < j):
            continue
        best, why = suggest([(M[i], looks.get(i) or {"sha": None}) for i in g], F, extra)
        fav = [i for i in g if M[i].get("fav")]
        keep = set(fav) or set(ok) or {best}
        mine = {i for i in g if chose.get(i, i in keep)} | set(fav)
        for i in g:
            reason = "Starred" if i in fav else "You kept this" if i in ok else why if i == best else None
            rows.append((i, min(g), int(i in (mine or keep)), int(i in chose), reason))
    with db.tx() as c:
        c.execute("DELETE FROM dupe_items")
        c.executemany("INSERT INTO dupe_items(media_id,grp,keep,chosen,reason) VALUES(?,?,?,?,?)", rows)


def open_groups():
    """Groups as they are now: files that went away or changed since are left out."""
    fav = "m.fav" if has_fav() else "0"
    G = defaultdict(list)
    for r in db.q(f"""SELECT d.grp,d.keep,d.reason,m.id,m.name,m.path,m.root,m.kind,m.size,m.mtime,m.w,m.h,m.taken,m.duration,m.status,
                      COALESCE({fav},0) fav,l.sha,l.size ls,l.mtime lm FROM dupe_items d JOIN media m ON m.id=d.media_id
                      LEFT JOIN dupe_looks l ON l.media_id=m.id WHERE m.missing=0 ORDER BY m.taken,m.id"""):
        if r.pop("ls") == r["size"] and r.pop("lm") == r["mtime"]:
            r["keep"] = int(bool(r["keep"] or r["fav"]))
            if r["fav"]:
                r["reason"] = "Starred"
            G[r["grp"]].append(r)
    fine = {(r["a"], r["b"]) for r in db.q("SELECT a,b FROM dupe_ok")}
    out = []
    for g, v in G.items():
        ids = sorted(r["id"] for r in v)
        if len(v) < 2 or all(r["fav"] for r in v) or all((a, b) in fine for n, a in enumerate(ids) for b in ids[n + 1:]):
            continue
        if not any(r["keep"] for r in v):      # the one to keep went away: the user has to choose again
            for r in v:
                r["keep"] = 1
        out.append({"id": g, "exact": len({r["sha"] or r["id"] for r in v}) == 1, "files": v})
    return sorted(out, key=lambda g: -sum(r["size"] for r in g["files"] if not r["keep"]))


# ---------- moving ----------
def review_folder(root):
    """Next to the library folder. A whole drive has nothing next to it, so there it goes inside; scans skip it by its marker."""
    root = os.path.normpath(root)
    parent, name = os.path.split(root)
    if not name or os.path.ismount(root):
        return os.path.join(root, SUFFIX[0].upper() + SUFFIX[1:])
    return os.path.join(parent, f"{name} - {SUFFIX}")


def prepare(folder, root):
    """Create the review folder and make sure moving there is a plain rename."""
    if not os.path.isdir(fs(root)):
        raise RuntimeError(f"The library folder was not found (is the drive plugged in?): {root}")
    try:
        os.makedirs(fs(folder), exist_ok=True)
        with open(fs(os.path.join(folder, MARKER)), "a"):
            pass
    except OSError as e:
        raise RuntimeError(f"The review folder could not be created: {folder} ({why_not(e)})")


def one_drive(a, b):
    if os.stat(fs(a)).st_dev != os.stat(fs(b)).st_dev:
        raise ValueError("The review folder is on another drive, so this file stays where it is")


def why_not(e):
    if isinstance(e, PermissionError):
        return "In use by another program, or Windows does not allow it"
    if isinstance(e, FileNotFoundError):
        return "Not found"
    if isinstance(e, OSError) and (e.errno == errno.EXDEV or getattr(e, "winerror", 0) == 17):
        return "It is on another drive"
    return str(e) or type(e).__name__


def unchanged(m, what="The file"):
    p = fs(m["path"])
    if os.path.islink(p):
        raise ValueError(f"{what} is only a link to another file")
    try:
        st = os.stat(p)
    except FileNotFoundError:
        raise ValueError(f"{what} is no longer there")
    if st.st_size != m["size"] or abs(st.st_mtime - m["mtime"]) > 2:
        raise ValueError(f"{what} changed since it was checked")
    return st


def free_name(folder, name, taken):
    """Never an existing file, and never a name an earlier moved file is still known by."""
    stem, ext = os.path.splitext(name)
    n, p = 1, os.path.join(folder, name)
    while os.path.normcase(p) in taken or os.path.lexists(fs(p)):
        n += 1
        p = os.path.join(folder, f"{stem} ({n}){ext}")
    return p


class durable:
    """The journal must be on the disk before the file moves, even if the power fails."""
    def __enter__(self):
        db.run("PRAGMA synchronous=FULL")

    def __exit__(self, *_):
        db.run("PRAGMA synchronous=NORMAL")


def note(i):
    """Copy one line of the journal to the second record, onto the disk before anything else happens."""
    r = db.one("SELECT * FROM set_aside WHERE id=?", (i,))
    with open(LOG, "ab+") as f:
        if f.seek(0, os.SEEK_END):
            f.seek(-1, os.SEEK_END)
            cut = f.read(1) != b"\n"      # a line cut short by a power failure must not swallow this one
        else:
            cut = False
        f.write(b"\n" * cut + json.dumps(r).encode() + b"\n")
        f.flush()
        os.fsync(f.fileno())


def mark(i, state):
    db.run("UPDATE set_aside SET state=? WHERE id=?", (state, i))
    note(i)


def recover():
    """Bring the journal of the loaded library in line with the second record, after a restore or a rescue."""
    schema()
    last = {}
    if LOG.exists():
        for line in LOG.read_text("utf8", errors="replace").splitlines():
            try:
                r = json.loads(line)
                last[r["from_path"], r["to_path"], round(r["time"], 3)] = r
            except (ValueError, KeyError, TypeError):
                pass       # the last line can be cut short by a power failure
    have = {(r["from_path"], r["to_path"], round(r["time"], 3)): r for r in db.q("SELECT * FROM set_aside")}
    for k in have.keys() - last.keys():
        note(have[k]["id"])
    for k, r in last.items():
        m = db.one("SELECT id FROM media WHERE path=?", (r["from_path"],))
        if k not in have:
            r = {**r, "media_id": m["id"] if m else None}
            r.pop("id", None)
            r["id"] = db.run(f"INSERT INTO set_aside({','.join(r)}) VALUES({','.join('?' * len(r))})", tuple(r.values()))
        elif have[k]["state"] != r["state"]:
            db.run("UPDATE set_aside SET state=? WHERE id=?", (r["state"], have[k]["id"]))
        if m and r["state"] in ("moved", "back"):
            here = os.path.lexists(fs(r["from_path"]))
            if here == (r["state"] == "back"):
                db.run("UPDATE media SET missing=? WHERE id=?", (int(not here), m["id"]))
    repair()


def finish(row, state):
    """Record where the file is now. The path check matters: the database may reuse the number of a removed file."""
    gone = state == "moved"
    with db.tx() as c:
        c.execute("UPDATE set_aside SET state=? WHERE id=?", (state, row["id"]))
        c.execute("UPDATE media SET missing=? WHERE path=?", (int(gone), row["from_path"]))
    note(row["id"])


settling = threading.RLock()      # repair() must not judge a move that is halfway, or it would be written down as failed


def ours(p, r):
    """Is the file at this path the one in the journal, and not another one with its name?"""
    try:
        st = os.lstat(fs(p))
    except OSError:
        return False
    return st.st_size == r["size"] and abs(st.st_mtime - r["mtime"]) <= 2


def repair():
    """Settle moves that were cut off by a crash. Only looks at the disk and corrects the records; no file is touched."""
    with settling:
        _repair()


def _repair():
    for r in db.q("SELECT * FROM set_aside WHERE state IN ('moving','returning')"):
        here, there = (os.path.lexists(fs(r[k])) for k in ("from_path", "to_path"))
        if there and not here:
            finish(r, "moved")
        elif here and not there:
            finish(r, "back" if r["state"] == "returning" else "failed")
        elif here and there:       # a rename cannot leave both, so one of them is another file
            still = ours(r["from_path"], r) and not ours(r["to_path"], r)
            mark(r["id"], "moved" if not still else "back" if r["state"] == "returning" else "failed")
        # neither: the drive is not plugged in. Try again another time


def chosen(ids):
    """The files the user agreed to move, checked against the groups as they are now."""
    want, G = {int(i) for i in ids}, open_groups()
    out = [(f, g) for g in G for f in g["files"] if f["id"] in want]
    if len(out) != len(want) or any(f["keep"] for f, _ in out):
        raise ValueError("The list changed in the meantime. Look at it again, then press the button once more")
    if not out:
        raise ValueError("Nothing is chosen")
    if any(all(f["id"] in want for f in g["files"]) for _, g in out):
        raise ValueError("At least one file of every group has to stay")
    return out


def move(job, ids):
    if t := busy((job,)):
        raise RuntimeError(f"Wait until this is finished first: {t}")
    repair()
    todo = chosen(ids)
    folders = {r: review_folder(r) for r in {f["root"] for f, _ in todo}}
    for r, d in folders.items():
        prepare(d, r)
    taken = {os.path.normcase(r["to_path"]) for r in db.q("SELECT to_path FROM set_aside WHERE state IN ('moving','moved','returning')")}
    batch = (db.one("SELECT MAX(batch) n FROM set_aside")["n"] or 0) + 1
    job.begin("Moving to the review folder", len(todo), sum(f["size"] for f, _ in todo))
    job.result.update(batch=batch, moved=0, bytes=0, dest=next(iter(folders.values())))
    known, done, current = {}, defaultdict(set), meta("sig") == signature()

    def content(m, what):
        st = unchanged(m, what)
        k = (m["path"], st.st_size, st.st_mtime_ns)
        if k not in known:
            known[k] = sha(m["path"], job)
        unchanged(m, what)
        return known[k]

    def check(f, g):
        """Everything that must hold right before the move: the file is the one the user saw, and one to keep is still there."""
        st = unchanged(f)
        stay = [k for k in g["files"] if k["keep"]]
        twin = [k for k in stay if f["sha"] and k["sha"] == f["sha"]]
        err = None
        for k in twin or stay:
            try:
                ks = unchanged(k, "The copy to keep")
                if ks.st_ino and (ks.st_dev, ks.st_ino) == (st.st_dev, st.st_ino):
                    raise ValueError("Both names are the same file on the disk")
                if twin and content(k, "The copy to keep") != content(f, "The file"):
                    raise ValueError("The two files are not exact copies any more")
                return
            except (OSError, ValueError) as e:
                err = why_not(e)
        raise ValueError(f"Left where it is. {err}")

    with durable():
        for f, g in todo:
            if job.cancelled():
                break
            if t := busy((job,)):
                job.problem("Stopped", f"Another job started: {t}")
                break
            job.note(f["id"], f["name"])
            ok, row = True, None
            try:
                check(f, g)
                if job.cancelled():
                    break
                rel = os.path.relpath(os.path.dirname(f["path"]), f["root"])
                if rel.split(os.sep)[0] == ".." or os.path.isabs(rel):
                    raise ValueError("The file is not inside its library folder")
                d = os.path.normpath(os.path.join(folders[f["root"]], rel))
                os.makedirs(fs(d), exist_ok=True)
                one_drive(f["path"], d)
                p = free_name(d, f["name"], taken)
                row = {"media_id": f["id"], "batch": batch, "root": f["root"], "folder": folders[f["root"]], "from_path": f["path"],
                       "to_path": p, "size": f["size"], "mtime": f["mtime"], "time": time.time(), "state": "moving"}
                with settling:
                    row["id"] = db.run(f"INSERT INTO set_aside({','.join(row)}) VALUES({','.join('?' * len(row))})", tuple(row.values()))
                    note(row["id"])
                    try:
                        os.rename(fs(f["path"]), fs(p))
                    except OSError:
                        if os.path.lexists(fs(f["path"])):
                            finish_failed(row)
                        raise
                    taken.add(os.path.normcase(p))
                    finish(row, "moved")
                done[g["id"]].add(f["id"])
                job.result["moved"] += 1
                job.result["bytes"] += f["size"]
            except (OSError, ValueError) as e:
                ok = False
                job.problem(f["name"], why_not(e))
            finally:
                job.note(f["id"])
            job.step(f["size"], ok)
    for g in {g["id"]: g for _, g in todo}.values():      # what the user kept side by side is not suggested again
        if done[g["id"]]:
            allow([f["id"] for f in g["files"] if f["keep"]])
    if current:        # moving files out does not make the last check out of date
        meta("sig", signature())
    job.phase = "Finished"


def finish_failed(row):
    mark(row["id"], "failed")


def put_back(job, rows):
    if t := busy((job,)):
        raise RuntimeError(f"Wait until this is finished first: {t}")
    repair()
    job.begin("Putting files back", len(rows))
    job.result.update(back=0)
    with durable():
        for r in rows:
            if job.cancelled():
                break
            if t := busy((job,)):
                job.problem("Stopped", f"Another job started: {t}")
                break
            name, ok = os.path.basename(r["from_path"]), True
            try:
                now = db.one("SELECT state FROM set_aside WHERE id=?", (r["id"],))["state"]
                if now != "moved":
                    raise ValueError("Already put back")
                if not os.path.lexists(fs(r["to_path"])):
                    raise ValueError("It is no longer in the review folder")
                if not os.path.isdir(fs(r["root"])):
                    raise ValueError(f"The library folder was not found: {r['root']}")
                if os.path.lexists(fs(r["from_path"])):
                    raise ValueError(f"Another file is now at its old place, so it stays in the review folder: {r['from_path']}")
                d = os.path.dirname(r["from_path"])
                os.makedirs(fs(d), exist_ok=True)
                one_drive(r["to_path"], d)
                with settling:
                    mark(r["id"], "returning")
                    try:
                        os.rename(fs(r["to_path"]), fs(r["from_path"]))
                    except OSError:
                        if os.path.lexists(fs(r["to_path"])):
                            mark(r["id"], "moved")
                        raise
                    finish(r, "back")
                job.result["back"] += 1
            except (OSError, ValueError) as e:
                ok = False
                job.problem(name, why_not(e))
            job.step(0, ok)
    job.phase = "Finished"


def allow(ids):
    ids = sorted(ids)
    with db.tx() as c:
        c.executemany("INSERT OR IGNORE INTO dupe_ok VALUES(?,?)", [(a, b) for n, a in enumerate(ids) for b in ids[n + 1:]])


# ---------- interface ----------
@router.get("/api/dupes")
def overview():
    G = open_groups()
    a = db.one("SELECT COUNT(*) n,COALESCE(SUM(size),0) size FROM set_aside WHERE state='moved'")
    for g in G:
        for f in g["files"]:
            f["folder"] = os.path.relpath(os.path.dirname(f["path"]), f.pop("root"))
            f.pop("sha"); f.pop("path"); f.pop("mtime"); f.pop("grp")
    return {"level": level(), "ran": meta("ran"), "stale": meta("sig") != signature() or meta("found_with") != level(), "groups": G, "aside": a,
            "unrated": db.one("SELECT COUNT(*) n FROM media WHERE missing=0 AND kind='photo' AND status='done' AND rated=0")["n"]}


@router.get("/api/dupes/count")
def count():
    return {"n": sum(any(not f["keep"] for f in g["files"]) for g in open_groups())}


@router.post("/api/dupes/find")
def start_find(b: dict = Body()):
    guard()
    if b.get("level"):
        if b["level"] not in LEVELS:
            raise ValueError("Unknown strictness")
        meta("level", b["level"])
    return jobs.start("dupes", "Look for duplicates", find).public()


@router.post("/api/dupes/keep")
def keep(b: dict = Body()):
    g = next((g for g in open_groups() if any(f["id"] == b["id"] for f in g["files"])), None)
    if not g:
        raise ValueError("This group is not in the list any more")
    f = next(f for f in g["files"] if f["id"] == b["id"])
    if not b.get("keep"):
        if f["fav"]:
            raise ValueError("Starred files are always kept. Remove the star first")
        if not any(o["keep"] for o in g["files"] if o is not f):
            raise ValueError("At least one file of the group has to stay")
    with db.tx() as c:         # the whole group as shown, so that it stays what the user saw
        c.executemany("UPDATE dupe_items SET keep=?,chosen=1 WHERE media_id=?",
                      [(int(bool(b.get("keep"))) if o is f else o["keep"], o["id"]) for o in g["files"]])
    return {}


@router.post("/api/dupes/keepall")
def keep_all(b: dict = Body()):
    ids = sorted(int(i) for i in b["ids"])
    if b.get("undo"):
        with db.tx() as c:
            c.executemany("DELETE FROM dupe_ok WHERE a=? AND b=?", [(x, y) for n, x in enumerate(ids) for y in ids[n + 1:]])
    else:
        allow(ids)
    return {}


@router.post("/api/dupes/plan")
def plan(b: dict = Body()):
    """What a move would do, for the question before it."""
    if t := busy():
        raise RuntimeError(f"Wait until this is finished first: {t}")
    todo = chosen(b["ids"])
    going = {int(i) for i in b["ids"]}
    reels = [h["name"] for h in db.q("SELECT name,items FROM highlights ORDER BY id") if any(x.get("media") in going for x in json.loads(h["items"] or "[]"))]
    return {"n": len(todo), "reels": reels, "size": sum(f["size"] for f, _ in todo), "folders": sorted({review_folder(f["root"]) for f, _ in todo})}


@router.post("/api/dupes/move")
def start_move(b: dict = Body()):
    p = plan(b)
    if (p["n"], p["size"]) != (b.get("n"), b.get("size")):
        raise ValueError("The list changed in the meantime. Look at it again, then press the button once more")
    ids = list(b["ids"])
    return jobs.start("setaside", f"Set {p['n']:,} {'file' if p['n'] == 1 else 'files'} aside", lambda j: move(j, ids)).public()


@router.get("/api/dupes/aside")
def aside():
    if not busy():
        repair()
    out, lost = defaultdict(list), 0
    for r in db.q("""SELECT s.*,m.id mid,m.kind FROM set_aside s LEFT JOIN media m ON m.id=s.media_id AND m.path=s.from_path
                     WHERE s.state='moved' ORDER BY s.id"""):
        if not os.path.lexists(fs(r["to_path"])):
            if r["mid"] and ours(r["from_path"], r):       # put back by hand in Explorer
                finish(r, "back")
            else:
                lost += 1
            continue
        out[r["batch"]].append({"id": r["id"], "media": r["mid"], "kind": r["kind"], "name": os.path.basename(r["from_path"]),
                                "from": os.path.relpath(r["from_path"], r["root"]), "size": r["size"], "time": r["time"], "folder": r["folder"]})
    return {"lost": lost, "folders": sorted({f["folder"] for v in out.values() for f in v}),
            "batches": [{"id": b, "time": v[0]["time"], "files": v} for b, v in sorted(out.items(), reverse=True)]}


@router.post("/api/dupes/putback")
def start_back(b: dict = Body()):
    if t := busy():
        raise RuntimeError(f"Wait until this is finished first: {t}")
    if b.get("batch"):
        rows = db.q("SELECT * FROM set_aside WHERE state='moved' AND batch=? ORDER BY id", (int(b["batch"]),))
    else:
        rows = [r for i in b.get("ids") or [] for r in db.q("SELECT * FROM set_aside WHERE state='moved' AND id=?", (int(i),))]
    rows = [r for r in rows if not b.get("batch") or os.path.lexists(fs(r["to_path"]))]     # ones the user deleted are not an error
    if not rows:
        raise ValueError("There is nothing to put back")
    return jobs.start("setaside", f"Put {len(rows):,} {'file' if len(rows) == 1 else 'files'} back", lambda j: put_back(j, rows)).public()


@router.post("/api/dupes/folder")
def show_folder(b: dict = Body()):
    if b.get("folder") not in {r["folder"] for r in db.q("SELECT DISTINCT folder FROM set_aside")} or not os.path.isdir(b["folder"]):
        raise ValueError("The review folder was not found")
    if sys.platform == "win32":
        subprocess.Popen(f'explorer "{b["folder"]}"')
    return {}
