"""Finds media, analyses it, and stores who and what appears when."""
import json, os, threading
from collections import defaultdict
import numpy as np
import db, people
from config import CPU, DATA, FACES, MARKER, PREVIEWS, THUMBS, settings, video_slots, workers
from engine import pool
from jobs import run_parallel
from media import frames, kind_of, load_photo, probe, save_jpg, taken_from_name


def iou(a, b):
    x = max(0, min(a[2], b[2]) - max(a[0], b[0])); y = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    i = x * y
    return i / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - i + 1e-9)


class FaceTrack:
    def __init__(self):
        self.sum, self.w, self.times, self.best, self.crop, self.size = np.zeros(512), 0.0, [], -1, None, 0

    def add(self, t, f, img):
        h, w = img.shape[:2]
        x1, y1, x2, y2 = f["box"]
        px = min(x2 - x1, y2 - y1)
        quality = f["score"] * min(1.0, px / 90)
        self.sum += f["emb"] * quality ** 2
        self.w += quality ** 2
        self.last, self.box = t, f["box"]
        self.times.append([round(t, 2), round(x1 / w, 4), round(y1 / h, 4), round((x2 - x1) / w, 4), round((y2 - y1) / h, 4)])
        self.size = max(self.size, (y2 - y1) / h)
        if quality > self.best:
            self.best = quality
            m = (y2 - y1) * 0.45
            cy, cx, s = (y1 + y2) / 2, (x1 + x2) / 2, max(x2 - x1, y2 - y1) / 2 + m
            a, b, c, d = int(max(0, cy - s)), int(min(h, cy + s)), int(max(0, cx - s)), int(min(w, cx + s))
            self.crop = img[a:b, c:d].copy()

    @property
    def emb(self):
        return self.sum / (np.linalg.norm(self.sum) + 1e-9)


class Tracker:
    """Links detections over time. A face track is one person; a body track follows them when turned away."""
    def __init__(self, dt):
        self.dt, self.tracks, self.bodies = dt, [], []
        self.n = self.with_humans = self.max_humans = 0
        self.tags = defaultdict(int)

    def frame(self, t, img, faces, objects):
        self.n += 1
        h, w = img.shape[:2]
        # a face can only continue one track per frame
        pairs = []
        for i, f in enumerate(faces):
            for j, tr in enumerate(self.tracks):
                gap = t - tr.last
                if gap <= 0:
                    continue
                sim = float(f["emb"] @ tr.emb)
                near = iou(f["box"], tr.box) if gap <= 2 * self.dt + 0.01 else 0
                if sim > 0.5 or (near > 0.25 and sim > 0.2):
                    pairs.append((sim + near, i, j))
        ui, uj, ids = set(), set(), {}
        for _, i, j in sorted(pairs, reverse=True):
            if i not in ui and j not in uj:
                ui.add(i); uj.add(j); ids[i] = j
        for i, f in enumerate(faces):
            if i not in ids:
                self.tracks.append(FaceTrack())
                ids[i] = len(self.tracks) - 1
            self.tracks[ids[i]].add(t, f, img)

        humans = [b for l, _, b in objects if l == "person"]
        used = set()
        for b in sorted(humans, key=lambda b: -(b[2] - b[0]) * (b[3] - b[1])):
            best, bi = 0.3, None
            for k, bt in enumerate(self.bodies):
                if k not in used and t - bt["last"] <= 2 * self.dt + 0.01:
                    v = iou(b, bt["box"])
                    if v > best:
                        best, bi = v, k
            if bi is None:
                self.bodies.append({"times": [], "faces": []})
                bi = len(self.bodies) - 1
            used.add(bi)
            bt = self.bodies[bi]
            bt["last"], bt["box"] = t, b
            bt["times"].append(round(t, 2))
        # each face belongs to the smallest body whose upper half contains it
        for i, f in enumerate(faces):
            cx, cy = (f["box"][0] + f["box"][2]) / 2, (f["box"][1] + f["box"][3]) / 2
            own = [k for k in used for b in [self.bodies[k]["box"]]
                   if b[0] <= cx <= b[2] and b[1] <= cy <= b[1] + (b[3] - b[1]) * 0.55]
            if own:
                k = min(own, key=lambda k: np.prod(self.bodies[k]["box"][2:] - self.bodies[k]["box"][:2]))
                self.bodies[k]["faces"].append([round(t, 2), ids[i]])
        n = max(len(humans), len(faces))
        self.with_humans += n > 0
        self.max_humans = max(self.max_humans, n)
        for l in {l for l, _, _ in objects if l != "person"}:
            self.tags[l] += 1

    def save(self, mid, extra):
        with db.tx() as c:
            # on a repeat analysis, carry the user's own decisions over to the matching new faces
            old = [(np.frombuffer(r["emb"], np.float16).astype(np.float32), r) for r in c.execute(
                "SELECT * FROM tracks WHERE media_id=? AND (source='user' OR ignored=1)", (mid,)).fetchall()]
            c.execute("DELETE FROM tracks WHERE media_id=?", (mid,))
            c.execute("DELETE FROM bodies WHERE media_id=?", (mid,))
            c.execute("DELETE FROM tags WHERE media_id=?", (mid,))
            ids = []
            for tr in self.tracks:
                ids.append(c.execute("INSERT INTO tracks(media_id,emb,quality,size,times) VALUES(?,?,?,?,?)",
                                     (mid, tr.emb.astype(np.float16).tobytes(), tr.best, tr.size,
                                      json.dumps(tr.times))).lastrowid)
                if old:
                    sim, r = max(((float(tr.emb @ e), r) for e, r in old), key=lambda x: x[0])
                    if sim > 0.6:
                        c.execute("UPDATE tracks SET person_id=?,source=?,sim=1,ignored=? WHERE id=?",
                                  (r["person_id"], r["source"], r["ignored"], ids[-1]))
            for b in self.bodies:
                if b["faces"]:
                    c.execute("INSERT INTO bodies VALUES(?,?,?)",
                              (mid, json.dumps(b["times"]), json.dumps([[t, ids[i]] for t, i in b["faces"]])))
            c.executemany("INSERT INTO tags VALUES(?,?,?)",
                          [(mid, l, 100 * k / self.n) for l, k in self.tags.items() if k >= min(2, self.n)])
            named = taken_from_name(c.execute("SELECT name FROM media WHERE id=?", (mid,)).fetchone()[0])
            if named:
                extra = {**extra, "taken": named}
            c.execute("DELETE FROM shots WHERE media_id=?", (mid,))
            cols = {**extra, "human_pct": 100 * self.with_humans / max(1, self.n), "max_humans": self.max_humans,
                    "sample_dt": self.dt, "status": "done", "error": None, "rated": 0}
            c.execute(f"UPDATE media SET {','.join(k + '=?' for k in cols)} WHERE id=?", (*cols.values(), mid))
        for i, tr in zip(ids, self.tracks):
            save_jpg(FACES / f"{i}.jpg", tr.crop, 200, 88)


META = ("w", "h", "duration", "fps", "codec", "hdr", "taken", "lat", "lon")


def do_photo(m, thorough):
    img, meta = load_photo(m["path"])
    save_jpg(THUMBS / f"{m['id']}.jpg", img, 480)
    tr = Tracker(1)
    tr.frame(0, img, *pool.analyse(img, thorough))
    tr.save(m["id"], {k: meta[k] for k in META if k in meta})


def do_video(m, fps, thorough, job, gpu):
    info = probe(m["path"])
    tr, thumb = Tracker(1 / fps), None
    target = info["duration"] / 3
    for t, img in frames(m["path"], info, fps, cancelled=job.cancelled, gpu=gpu):
        if thumb is None or t <= target:
            thumb = img
        tr.frame(t, img, *pool.analyse(img, thorough))
        if info["duration"]:
            job.note(m["id"], m["name"], min(1, t / info["duration"]))
    if job.cancelled():
        return
    if not info["duration"]:
        info["duration"] = tr.n / fps
    save_jpg(THUMBS / f"{m['id']}.jpg", thumb, 480)
    tr.save(m["id"], {k: info[k] for k in META if k in info})


def _gone(path, i):
    """Certain that nothing is at this path any more. An unreadable or unplugged place is not certain."""
    if path.endswith(f"|{i}"):      # parked by index(): its file was replaced by another one
        return True
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        pass
    return False


def _same(size, mtime, r):
    return size == r["size"] and abs(mtime - r["mtime"]) <= 2


def _moves(found, rows, open_roots, all_roots):
    """Which known file is now at which path: {id: path}. Only certain, one-to-one matches."""
    free = [p for p, (_, _, _, size, mtime) in found.items() if p not in rows or not _same(size, mtime, rows[p])]
    sizes = {found[p][3] for p in free}
    lost, stays = [], {}        # stays: something else is at the old path now
    for p, r in rows.items():
        if r["size"] in sizes and (r["root"] in open_roots or r["root"] not in all_roots):
            if p in found:
                if not _same(*found[p][3:], r):
                    lost.append(r); stays[r["id"]] = p
            elif _gone(p, r["id"]):
                lost.append(r)
    live, by_size, fits = {r["id"] for r in lost if not r["missing"]}, defaultdict(list), {}
    for r in lost:
        by_size[r["size"]].append(r)
    for p in free:
        _, name, kind, size, mtime = found[p]
        for r in by_size[size]:
            if r["kind"] == kind and _same(size, mtime, r):
                fits.setdefault(p, []).append((r["id"], r["name"].lower() == name.lower()))
    while True:
        out = _pair(fits, live)
        done = set(out.values())
        # a file edited in place, with a copy kept elsewhere, has not moved: its path must have been taken by another move
        drop = {i for i, p in stays.items() if i in out and p not in done}
        if not drop:
            return out
        fits = {p: [x for x in l if x[0] not in drop] for p, l in fits.items()}


def _pair(fits, live):
    """One-to-one matches. Files that were there until this scan go before ones lost earlier, and in both the same
    name goes first. Whatever still has several answers gets none."""
    out = {}
    for old, named in ((False, True), (False, False), (True, True), (True, False)):
        fit, back, done = {}, defaultdict(int), set(out.values())
        for p, l in fits.items():
            l = [] if p in done else [x for x in l if x[0] not in out]
            if old and sum(i in live for i, _ in l) > 1:      # a name must not settle it for one lost earlier
                l = []
            fit[p] = [i for i, same in l if (old or i in live) and (same or not named)]
            for i in fit[p]:
                back[i] += 1
        out.update({l[0]: p for p, l in fit.items() if len(l) == 1 and back[l[0]] == 1})
    return out


def index(roots, job):
    """Add new files, spot changed ones, follow moved ones, flag missing ones."""
    found, open_roots = {}, set()       # path: (root, name, kind, size, mtime)
    for root in roots:
        here = {}
        for d, dirs, files in os.walk(root) if os.path.isdir(root) else ():
            if MARKER in files:      # a folder TripSorter exported to: not source footage
                dirs[:] = []
                continue
            dirs[:] = [x for x in dirs if not x.startswith((".", "$"))]
            for f in files:
                kind = kind_of(f)
                if not kind or f.startswith("."):
                    continue
                p = os.path.join(d, f)
                try:
                    st = os.stat(p)
                except OSError as e:
                    job.problem(f, e); continue
                here[p] = (root, f, kind, st.st_size, st.st_mtime)
            job.phase = f"Finding files: {len(found) + len(here):,}"
            if job.cancelled():
                return
        if not os.path.isdir(root):     # asked after looking, in case the drive went away meanwhile
            job.problem(root, "Folder not found (is the drive plugged in?)")
            continue
        open_roots.add(root)
        found.update(here)
    rows = {r["path"]: r for r in db.q("SELECT id,path,root,name,kind,size,mtime,missing FROM media")}
    moved = {}
    # Windows ignores upper and lower case: a file renamed only in that way is still found at its old path
    case = {os.path.normcase(p): p for p in found if p not in rows}
    for p, r in list(rows.items()):
        q = case.get(os.path.normcase(p))
        if q and p not in found and r["root"] in open_roots:
            moved[r["id"]] = q
            rows[q] = rows.pop(p)
    moved.update(_moves(found, rows, open_roots, set(roots)))
    taken = {p: i for i, p in moved.items()}
    new, changed, back, gone, parked = [], [], [], [], []
    for p, (root, f, kind, size, mtime) in found.items():
        r = rows.get(p)
        if p in taken and taken[p] != (r or {}).get("id"):
            if r and r["id"] not in moved:      # its file was replaced by the moved one
                parked.append(r["id"])
                gone += [] if r["missing"] else [r["id"]]
        elif not r or (r["id"] in moved and moved[r["id"]] != p):
            new.append((p, root, f, kind, size, mtime, mtime))
        elif not _same(size, mtime, r):
            changed.append((size, mtime, mtime, r["id"]))
        elif r["missing"]:
            back.append(r["id"])
    gone += [r["id"] for p, r in rows.items() if p not in found and r["root"] in open_roots and not r["missing"] and r["id"] not in moved]
    with db.tx() as c:
        # paths are unique, so everyone steps aside before anyone takes a new place
        c.executemany("UPDATE media SET path=path||'|'||id WHERE id=?", [(i,) for i in [*moved, *parked]])
        c.executemany("UPDATE media SET path=?,root=?,name=?,missing=0 WHERE id=?", [(p, *found[p][:2], i) for i, p in moved.items()])
        c.executemany("INSERT OR IGNORE INTO media(path,root,name,kind,size,mtime,taken) VALUES(?,?,?,?,?,?,?)", new)
        c.executemany("UPDATE media SET size=?,mtime=?,taken=?,status='new',missing=0 WHERE id=?", changed)
        c.executemany("UPDATE media SET missing=0 WHERE id=?", [(i,) for i in back])
        c.executemany("UPDATE media SET missing=1 WHERE id=?", [(i,) for i in {*gone, *parked}])
    job.result.update(gone=len(gone), added=len(new) + len(changed), moved=len(moved))
    # the number of a removed file can go to a new one, which must not show the old picture
    paths = {n[0] for n in new}
    fresh = {str(r["id"]) for r in db.q("SELECT id,path FROM media") if r["path"] in paths} if new else set()
    old = fresh | {str(i) for *_, i in changed}
    for folder, sep, ids in ((PREVIEWS, ".", old), (DATA / "shots", "_", old), (THUMBS, ".", fresh)):
        for f in folder.glob("*.jpg") if ids else ():
            if f.name.split(sep)[0] in ids:
                try:
                    f.unlink(missing_ok=True)
                except OSError as e:
                    print("Old picture not removed:", e)


def scan(job, retry=False):
    roots = [r["path"] for r in db.q("SELECT path FROM roots")]
    index(roots, job)
    if job.cancelled():
        return
    if retry:
        db.run("UPDATE media SET status='new' WHERE status='error'")
    todo = db.q("SELECT id,path,name,kind,size FROM media WHERE status='new' AND missing=0 ORDER BY size DESC")
    if not todo:        # nothing to analyse: no need to wake the GPU
        job.phase = "Finished"
        return
    job.phase = "Loading the AI models"
    pool.ensure()
    job.result["device"] = pool.device
    s, w = settings(), workers()
    # Lengths first, for a fair estimate: how big a file is says little about how long it takes.
    job.begin("Reading how long the videos are", len(vids := [m for m in todo if m["kind"] == "video"]))
    length = {}

    def measure(m):
        if not job.cancelled():
            try:
                x = probe(m["path"])
                length[m["id"]] = (x["duration"] or 0) * (1 + x["w"] * x["h"] * min(x["fps"] or 30, 120) / 2.5e8) + 1
            except Exception:       # reported when its turn comes
                pass
            job.step()
    run_parallel([(min(8, CPU), vids, measure)])
    cost = lambda m: 1 if m["kind"] == "photo" else length.get(m["id"]) or m["size"] / 6e6 + 1
    job.begin("Analysing", len(todo), sum(map(cost, todo)), {k: sum(cost(m) for m in todo if m["kind"] == k) for k in ("photo", "video")})

    slots = video_slots()
    decoders = threading.Semaphore(slots)

    def work(m):
        if job.cancelled():
            return
        job.note(m["id"], m["name"], 0, cost(m), m["kind"])
        ok = True
        try:
            if m["kind"] == "photo":
                do_photo(m, s["thorough"])
            else:
                gpu = decoders.acquire(blocking=False)     # spare workers decode on the CPU
                try:
                    do_video(m, s["sample_fps"], s["thorough"], job, gpu)
                finally:
                    if gpu:
                        decoders.release()
        except Exception as e:
            ok = False
            msg = "This photo is damaged, or in a format that cannot be read" if type(e).__name__ == "UnidentifiedImageError" else str(e) or type(e).__name__
            job.problem(m["name"], msg)
            db.run("UPDATE media SET status='error', error=? WHERE id=?", (msg[-300:], m["id"]))
        job.note(m["id"])
        if not job.cancelled():
            job.step(cost(m), ok, m["kind"])

    if todo:
        job.result["note"] = f"{slots} videos on the GPU, {w['cpu_videos']} on the CPU and {w['photos']} photos at once"
        run_parallel([(slots + w["cpu_videos"], [m for m in todo if m["kind"] == "video"], work),
                      (w["photos"], [m for m in todo if m["kind"] == "photo"], work)])
    job.active.clear()
    job.phase = "Grouping faces"
    people.refresh()
    job.phase = "Finished"
