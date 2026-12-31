"""Best-of: rates every shot, picks a varied selection to the user's rules, and lays it out in time."""
import json, os, subprocess, threading, time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from fastapi import APIRouter, Body
import cv2, numpy as np
import db, engine, reel
from config import DATA, FACES, FFMPEG, MODELS, NO_WINDOW, video_slots, workers
import jobs
from jobs import run_parallel
from media import frames, load_photo, probe, taken_from_name

TASTE = np.load(Path(__file__).parent / "taste.npz")
MODEL = "clip_b32.onnx"
MEAN, STD = np.float32([0.48145466, 0.4578275, 0.40821073]), np.float32([0.26862954, 0.26130258, 0.27577711])
JUNK = 0.01          # tickets, documents, screenshots: more like paper than like any scene
STAR = 2.0           # outweighs any difference in looks between two shots
PACE = {"calm": 4.2, "normal": 2.8, "fast": 1.6}
_net, _lock = None, threading.Lock()
router = APIRouter()


def net():
    global _net
    with _lock:
        if _net is None:
            if not (MODELS / MODEL).exists():
                raise RuntimeError(f"Best of and highlight videos need one more file. Copy {MODEL} into {MODELS}")
            try:
                n = engine.Net(MODEL, (8, 3, 224, 224))
                n.warm_up()
            except Exception:
                if engine.cpu_only:
                    raise
                engine.cpu_only = True
                try:
                    n = engine.Net(MODEL, (8, 3, 224, 224))
                    n.warm_up()
                finally:
                    engine.cpu_only = False
            _net = n
    return _net


def look(imgs):
    """Embeddings for a list of BGR images, plus sharpness and exposure."""
    X, meta = [], []
    for im in imgs:
        h, w = im.shape[:2]
        r = 224 / min(h, w)
        s = cv2.resize(im, (max(224, round(w * r)), max(224, round(h * r))), interpolation=cv2.INTER_AREA)
        h, w = s.shape[:2]
        c = s[(h - 224) // 2:(h - 224) // 2 + 224, (w - 224) // 2:(w - 224) // 2 + 224, ::-1]
        X.append(((c.astype(np.float32) / 255 - MEAN) / STD).transpose(2, 0, 1))
        r = 512 / max(im.shape[:2])
        g = cv2.cvtColor(cv2.resize(im, None, fx=r, fy=r, interpolation=cv2.INTER_AREA) if r < 1 else im, cv2.COLOR_BGR2GRAY)
        # the sharpest areas count: a soft background is fine, a frame with nothing in focus is not
        lap = np.abs(cv2.Laplacian(g, cv2.CV_32F))
        meta.append((float(np.percentile(lap, 95)), float(g.mean() / 255)))
    out = []
    for a in range(0, len(X), 8):
        x = np.stack(X[a:a + 8])
        n = len(x)
        if n < 8:
            x = np.concatenate([x, np.zeros((8 - n, 3, 224, 224), np.float32)])
        out.append(net()(x)[0][:n])
    E = np.concatenate(out)
    return E / (np.linalg.norm(E, axis=1, keepdims=True) + 1e-9), meta


class Eyes(engine.Engine):
    """Only the face finder, for reading how a face is turned."""
    def __init__(self):
        self.det, self.anchors = {640: engine.Net("det_10g.onnx", (1, 3, 640, 640))}, {}


def eye_turn(k, near=45):
    """The turn that puts these two eyes level, or 0 when the head is only tilted."""
    a = np.degrees(np.arctan2(*(k[1] - k[0])[::-1]))
    b = int(round(a / 90)) * 90 % 360
    return (360 - b) % 360 if abs((a - b + 180) % 360 - 180) < near else 0


def find_turned(job):
    """Phones sometimes save a shot sideways. The line between people's eyes tells; the turn that fixes it is stored."""
    todo = defaultdict(list)
    for r in db.q("""SELECT t.id,t.media_id FROM tracks t JOIN media m ON m.id=t.media_id
                     WHERE m.turn IS NULL AND m.missing=0 AND t.person_id IS NOT NULL AND t.quality>0.35 ORDER BY t.quality DESC"""):
        if len(todo[r["media_id"]]) < 6:
            todo[r["media_id"]].append(r["id"])
    if not todo:
        return
    job.phase = "Checking which way is up"
    e = engine.pool.engine or Eyes()

    def sideways(mid, turn):
        """Someone lying down looks the same in a face cutout, so the whole picture has to be clearly easier to read when turned."""
        m = db.one("SELECT id,path,kind FROM media WHERE id=?", (mid,))
        seen = sorted((p for r in db.q("SELECT times FROM tracks WHERE media_id=?", (mid,)) for p in json.loads(r["times"])), key=lambda p: -p[3] * p[4])
        at = []
        for p in seen:
            if all(abs(p[0] - t) > 0.7 for t in at):
                at.append(p[0])
        now = then = 0.0
        agree = []      # for each moment: the share of all faces in the picture whose eyes ask for this turn
        for t in at[:8]:
            if job.cancelled():
                return False
            try:
                im = reel.still(m, t, 0, 1280)[..., ::-1]
            except Exception:
                continue
            _, S, K = e._detect(np.ascontiguousarray(im), 640, 0.05)
            _, S2, _ = e._detect(np.ascontiguousarray(np.rot90(im, -(turn // 90))), 640, 0.05)
            now, then = now + float(max(S, default=0)), then + float(max(S2, default=0))
            if (eyes := [eye_turn(k) == turn for k, x in zip(K, S) if x >= 0.5]):
                agree.append(sum(eyes) / len(eyes))
        return bool(agree) and sum(agree) / len(agree) >= 0.7 and then >= now

    def one(mid):
        votes = Counter()
        for t in todo[mid]:
            im = cv2.imdecode(np.fromfile(FACES / f"{t}.jpg", np.uint8), 1) if (FACES / f"{t}.jpg").exists() else None
            if im is None or job.cancelled():
                continue
            pad = cv2.copyMakeBorder(im, *[max(im.shape) // 2] * 4, cv2.BORDER_CONSTANT)
            B, S, K = e._detect(pad, 640, 0.45)
            if len(S):
                k = K[((B[:, 2] - B[:, 0]) * S).argmax()]
                votes[eye_turn(k, 30)] += 1
        top = votes.most_common(1)
        turn = top[0][0] if top and top[0][1] > sum(votes.values()) * 0.6 else 0
        turn = turn if turn and sideways(mid, turn) else 0
        if not job.cancelled():
            db.run("UPDATE media SET turn=? WHERE id=?", (turn, mid))
    run_parallel([(4, list(todo), one)])


def rate(job):
    """One pass over everything that has no rating yet."""
    todo = db.q("SELECT id,path,name,kind,size,duration FROM media WHERE rated=0 AND status='done' AND missing=0 ORDER BY size DESC")
    job.phase = "Loading the rating model"
    if todo:
        net()
    cost = lambda m: 1.0 if m["kind"] == "photo" else 1 + (m["duration"] or 0) / 6
    job.begin("Rating shots", len(todo), sum(map(cost, todo)))
    slots, w = video_slots(), workers()

    def one(m):
        if job.cancelled():
            return
        job.note(m["id"], m["name"])
        ok = True
        try:
            rows, buf = [], []

            def flush():
                if buf:
                    E, meta = look([i for _, i in buf])
                    good = (E @ TASTE["good"].T).mean(1) - (E @ TASTE["bad"].T).mean(1)
                    sc = E @ TASTE["scene"].T
                    junk = (E @ TASTE["junk"].T).max(1) - sc.max(1)
                    for k, (t, _) in enumerate(buf):
                        rows.append((m["id"], t, float(good[k]), float(junk[k]), *meta[k], str(TASTE["scene_names"][sc[k].argmax()]),
                                     E[k].astype(np.float16).tobytes()))
                    buf.clear()
            if m["kind"] == "photo":
                buf.append((0, load_photo(m["path"], 1024)[0]))
            else:
                step = 2 if (m["duration"] or 0) > 300 else 1
                info = probe(m["path"])
                for quick in (True, False):      # some files have too few key frames
                    try:
                        for t, im in frames(m["path"], info, 1 / step if quick else 1, 512, job.cancelled, True, quick):
                            buf.append((t, im.copy()))
                            if len(buf) == 8:
                                flush()
                        break
                    except ValueError:
                        if not quick:
                            raise
            flush()
            if job.cancelled():
                return
            with db.tx() as c:
                c.execute("DELETE FROM shots WHERE media_id=?", (m["id"],))
                c.executemany("INSERT INTO shots(media_id,t,good,junk,sharp,light,scene,emb) VALUES(?,?,?,?,?,?,?,?)", rows)
                c.execute("UPDATE media SET rated=1 WHERE id=?", (m["id"],))
        except Exception as e:
            ok = False
            job.problem(m["name"], e)
        finally:
            job.note(m["id"])
        job.step(cost(m), ok)
    run_parallel([(slots, [m for m in todo if m["kind"] == "video"], one), (w["photos"], [m for m in todo if m["kind"] == "photo"], one)])
    if not job.cancelled():
        find_turned(job)
        job.phase = "Choosing the best of the trip"
        best_of()
        job.phase = "Finished"


# ---------- choosing ----------
def _rank(x):
    return np.argsort(np.argsort(x)) / max(1, len(x) - 1)


def when(m):
    return taken_from_name(m["name"]) or m["taken"] or m["mtime"]


def candidates(o, clip=3.0):
    """Every moment that satisfies the rules, with a score from 0 to about 1."""
    M = {m["id"]: m for m in db.q("SELECT id,path,name,kind,taken,mtime,w,h,duration,fps,hdr,override,turn,fav FROM media WHERE missing=0 AND status='done' AND rated=1")}
    kinds = {"photos": ("photo",), "videos": ("video",)}.get(o.get("use"), ("photo", "video"))
    lo = time.mktime(time.strptime(o["from"], "%Y-%m-%d")) if o.get("from") else 0
    hi = time.mktime(time.strptime(o["to"], "%Y-%m-%d")) + 86400 if o.get("to") else 9e12
    M = {i: m for i, m in M.items() if m["kind"] in kinds and lo <= when(m) < hi}
    seen = defaultdict(list)       # who is on screen when
    for r in db.q("SELECT media_id,person_id,segments FROM media_people"):
        seen[r["media_id"]].append((r["person_id"], json.loads(r["segments"])))
    faces = defaultdict(list)      # (time, height, x, y, named) of faces
    for r in db.q("SELECT media_id,person_id,times,size FROM tracks WHERE size>0.05"):
        if r["media_id"] in M:
            faces[r["media_id"]] += [(x[0], x[4], x[1] + x[3] / 2, x[2] + x[4] / 2, r["person_id"]) for x in json.loads(r["times"])]
    want, leave = set(o.get("people") or []), set(o.get("leave_out") or [])
    rows, E = [], []
    for s in db.q("SELECT media_id,t,good,junk,sharp,light,scene,emb FROM shots ORDER BY media_id,t"):
        m = M.get(s["media_id"])
        chosen = bool(m and m["fav"] and m["kind"] == "photo")      # a starred photo may be dark or crowded, but never a ticket or passport
        if not m or s["junk"] > JUNK or not (chosen or 0.09 < s["light"] < 0.93):
            continue
        t0, t1 = s["t"], s["t"] + clip
        if m["kind"] == "video":
            if m["duration"] < 1.2 or (t0 > 0.5 and t1 > m["duration"]):
                continue
            who = {p for p, seg in seen[m["id"]] if any(a < t1 + 0.3 and b > t0 - 0.3 for a, b in seg)}
            fs = [f for f in faces[m["id"]] if t0 - 0.3 <= f[0] <= t1 + 0.3]
        else:
            who, fs = {p for p, _ in seen[m["id"]]}, faces[m["id"]]
        if who & leave or (want and who and not who & want):
            continue
        close = max((f[1] for f in fs if not f[4]), default=0)     # strangers filling the frame spoil a shot
        if not who and close > 0.14 and not chosen:
            continue
        if m["override"] == "people" and not who:
            continue
        mine = [f for f in fs if f[4] in (want or who)]
        rows.append({"media": m["id"], "t": t0, "kind": m["kind"], "when": when(m) + t0, "who": sorted(who), "scene": s["scene"],
                     "good": s["good"], "sharp": s["sharp"], "face": max((f[1] for f in mine), default=0),
                     "stranger": close, "n": len(who), "fav": bool(m["fav"]), "fx": float(np.mean([f[2] for f in mine])) if mine else None,
                     "fy": float(np.mean([f[3] for f in mine])) if mine else None})
        E.append(s["emb"])
    if not rows:
        return rows, np.zeros((0, 512), np.float32), M
    E = np.frombuffer(b"".join(E), np.float16).reshape(-1, 512).astype(np.float32)
    good, sharp, kind = (np.array([r[k] for r in rows]) for k in ("good", "sharp", "kind"))
    score = np.zeros(len(rows))
    for k in set(kind):       # photos and video frames are judged among their own kind
        z = kind == k
        score[z] = 0.72 * _rank(good[z]) + 0.28 * np.minimum(1, _rank(sharp[z]) * 1.6)
    for i, r in enumerate(rows):
        if r["who"]:       # people should be seen, not just be there
            score[i] += 0.14 if 0.07 < r["face"] < 0.5 else -0.28 if r["face"] < 0.05 else 0
            score[i] += 0.05 * min(3, r["n"] - 1)
        m = M[r["media"]]
        a = (m["w"] or 1) / (m["h"] or 1)
        a, b = 1 / a if (m["turn"] or 0) % 180 else a, {"tall": 9 / 16, "wide": 16 / 9, "square": 1}.get(o.get("shape"), 0)
        if b and o.get("fit") != "fill" and min(a, b) / max(a, b) < 0.55:
            score[i] -= 0.16       # would need blurred edges in this shape
        score[i] -= 0.5 * r["stranger"]
        r["score"] = float(score[i])
    return rows, E, M


def pick(rows, E, n, o, taken=(), banned=(), rng=None):
    """Greedy choice of n moments: good ones, unlike each other, spread over the days of the trip."""
    if not rows:
        return []
    score = np.array([r["score"] for r in rows])
    if rng:
        score = score + rng.normal(0, 0.09, len(score))
    media, t, at = (np.array([r[k] for r in rows]) for k in ("media", "t", "when"))
    day = np.array([datetime.fromtimestamp(x).toordinal() for x in at])
    ppl = np.array([bool(r["who"]) for r in rows])
    fav = np.array([r["fav"] for r in rows])
    star = STAR * fav
    theme = o.get("theme", "mix")
    ok = ppl if theme == "people" else ~ppl if theme == "environment" else np.ones(len(rows), bool)
    for m, x in banned:
        ok &= ~((media == m) & (np.abs(t - x) < 4))
    days, cnt = np.unique(day[ok], return_counts=True) if ok.any() else ([], [])
    share = np.sqrt(cnt) / np.sqrt(cnt).sum() if len(days) else []
    quota = {d: max(1, int(np.ceil(n * s))) for d, s in zip(days, share)}
    share_p = float(o.get("people_share", 50)) / 100
    out, used, npl = [], Counter(), 0
    near = np.zeros(len(rows))         # closeness to what is already chosen

    def add(i):
        nonlocal npl, near
        out.append(i)
        used[day[i]] += 1
        npl += ppl[i]
        near = np.maximum(near, E @ E[i])
        ok[(media == media[i]) & (np.abs(t - t[i]) < 12)] = False
        score[np.abs(at - at[i]) < 90] -= 0.12
        score[np.abs(at - at[i]) < 1500] -= 0.1      # move on to the next place
        if fav[i]:       # a star counts once per file, and less and less for shots of the same moment
            twin = fav & (E @ E[i] > 0.9) & (np.abs(at - at[i]) < 600)
            star[(media == media[i]) | twin] = 0
            star[np.abs(at - at[i]) < 90] *= 0.5
            if sum(twin[j] for j in out) > 1:
                ok[twin] = False
    for i in taken:
        add(i)
    while len(out) < n and ok.any():
        s = score + star - 2.0 * np.maximum(0, near - 0.68)
        s = np.where(ok, s, -9)
        full = np.array([used[d] >= quota.get(d, 0) for d in day])
        s -= np.where(star > 0, 0.3, 1.0) * full
        if theme == "mix":
            s -= (1.0 + star) * (ppl if npl >= round(share_p * (len(out) + 1)) else ~ppl)
        i = int(s.argmax())
        if s[i] <= -5:
            break
        add(i)
    return out


def best_of(n=400):
    with db.tx() as c:
        c.execute("UPDATE media SET best_all=NULL,best_people=NULL,best_environment=NULL")
    rows, E, _ = candidates({})
    keep = {}
    for i, r in enumerate(rows):       # each file enters with its best moment
        r["fav"] = False       # stars are added when the album is read (favs.best), so they can change at any time
        if r["media"] not in keep or r["score"] > rows[keep[r["media"]]]["score"]:
            keep[r["media"]] = i
    k = list(keep.values())
    rows, E = [rows[i] for i in k], E[k] if k else E
    for th, col in (("mix", "best_all"), ("people", "best_people"), ("environment", "best_environment")):
        got = pick(rows, E, min(n, len(rows)), {"theme": th, "people_share": 45})
        with db.tx() as c:
            c.executemany(f"UPDATE media SET {col}=? WHERE id=?", [(j + 1, rows[i]["media"]) for j, i in enumerate(got)])


def steadiness(m, t, need):
    """Look at the real footage around t and return the calmest start and how shaky it is (0 calm, 1 and up shaky)."""
    old = db.one("SELECT start,shake FROM steady WHERE media_id=? AND t=?", (m["id"], round(t, 2)))
    if old:
        return old["start"], old["shake"]
    a = max(0.0, t - 0.8)
    r = subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-ss", f"{a:.2f}", "-t", f"{need + 2.0:.2f}", "-threads", "2", "-i", m["path"],
                        "-map", "0:v:0", "-an", "-vf", "fps=10,scale=160:160,format=gray", "-f", "rawvideo", "-"],
                       capture_output=True, creationflags=NO_WINDOW, timeout=90)
    F = np.frombuffer(r.stdout, np.uint8)
    F = F[:len(F) // 25600 * 25600].reshape(-1, 160, 160).astype(np.float32)
    start, shake = t, 0.6
    if len(F) > 8:
        win = cv2.createHanningWindow((160, 160), cv2.CV_32F)
        d = np.array([cv2.phaseCorrelate(p, q, win)[0] for p, q in zip(F, F[1:])]) / 1.6     # percent of the frame per 0.1 s
        jerk = np.r_[np.linalg.norm(np.diff(d, axis=0), axis=1), 0]     # changes of direction are shake; an even pan is not
        speed = np.linalg.norm(d, axis=1)
        cost = np.minimum(jerk, 8) * 0.8 + np.maximum(0, speed - 3) * 0.3
        k = max(4, min(len(cost), int(need * 10)))
        s = np.convolve(cost, np.ones(k) / k, "valid")
        i = int(s[:18].argmin())
        start, shake = a + i / 10, float(s[i])
    start = max(0.0, min(start, (m["duration"] or start + need) - need - 0.05))
    db.run("INSERT OR REPLACE INTO steady VALUES(?,?,?,?)", (m["id"], round(t, 2), start, shake))
    return start, shake


# ---------- laying out ----------
def beats(path):
    """Beat times and length of a music file."""
    r = subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-i", path, "-map", "0:a:0", "-ac", "1", "-ar", "22050", "-f", "f32le", "-"],
                       capture_output=True, creationflags=NO_WINDOW, timeout=120)
    x = np.frombuffer(r.stdout, np.float32)
    if len(x) < 22050 * 5:
        raise ValueError("That music file could not be read, or is shorter than 5 seconds")
    hop, sr = 512, 22050
    n = (len(x) - 1024) // hop
    win = np.hanning(1024).astype(np.float32)
    mag = np.empty((n, 513), np.float32)
    for a in range(0, n, 4096):
        idx = np.arange(a, min(n, a + 4096))[:, None] * hop + np.arange(1024)
        mag[a:a + len(idx)] = np.log1p(20 * np.abs(np.fft.rfft(x[idx] * win)))
    on = np.maximum(0, np.diff(mag, axis=0)).sum(1)
    on = on - np.convolve(on, np.ones(43) / 43, "same")
    on = np.maximum(0, on) / (on.std() + 1e-9)
    fr = sr / hop
    ac = np.correlate(on, on, "full")[len(on) - 1:]
    lags = np.arange(int(fr * 60 / 180), int(fr * 60 / 70))
    lag = lags[(ac[lags] * np.exp(-0.5 * (np.log2(lags / (fr * 0.5)) / 0.7) ** 2)).argmax()]
    best, prev = on.copy(), np.full(len(on), -1)        # dynamic programming beat tracking (Ellis 2007)
    span = np.arange(-2 * lag, -lag // 2)
    pen = -80 * np.log(-span / lag) ** 2
    for i in range(2 * lag, len(on)):
        c = best[i + span] + pen
        k = int(c.argmax())
        if c[k] > 0:
            best[i] += c[k]; prev[i] = i + span[k]
    i, out = len(on) - 1 - int(best[::-1][:2 * lag].argmax()), []
    while i >= 0:
        out.append(i / fr + 0.046); i = prev[i]
    return out[::-1], len(x) / sr


def lay_out(items, o, beat=None):
    """Give every clip its length. With music, cuts fall on beats."""
    base, x = PACE.get(o.get("pace"), 2.8), 0.0
    for it in items:
        want = base * (0.9 if it["kind"] == "photo" else 1.0)
        want = min(want, it.get("room", want))
        end = x + want
        if beat:
            near = [b for b in beat if x + want * 0.6 <= b <= x + min(want * 1.35, it.get("room", 99))]
            if near:
                end = min(near, key=lambda b: abs(b - end))
        it["dur"] = round(end - x, 3)
        x = end
    return items


def _slow(o, m, who):
    return bool(o.get("slow") and m["kind"] == "video" and (m["fps"] or 0) >= 49 and not who)


def _finish(rows, idx, M, o, need, job=None):
    """Check chosen video moments against the real footage."""
    out = {}

    def one(i):
        r, m = rows[i], M[rows[i]["media"]]
        it = {"media": r["media"], "t": r["t"], "kind": r["kind"], "who": r["who"], "scene": r["scene"], "when": r["when"],
              "score": round(r["score"], 3), "fx": r["fx"], "fy": r["fy"], "turn": m["turn"] or 0, "shake": 0.0, "i": i}
        if m["kind"] == "video" and not (job and job.cancelled()):
            it["slow"] = _slow(o, m, r["who"])
            it["t"], it["shake"] = steadiness(m, r["t"], need)
            it["room"] = round(max(0.8, ((m["duration"] or 3) - it["t"] - 0.1) * (2 if it["slow"] else 1)), 2)
        out[i] = it
        if job:
            job.step(1)
    run_parallel([(max(2, workers()["videos"]), list(idx), one)])
    return [out[i] for i in idx]


def choose(job, o, keep=(), banned=(), rng=None, size=None):
    """Pick and lay out the shots for one video. Returns None when cancelled."""
    job.phase = "Finding the best moments"
    base = PACE.get(o.get("pace"), 2.8)
    beat, n = size or _size(o)
    rows, E, M = candidates(o, base)
    fixed = [k for k in keep if k["media"] in M]
    pinned = []
    for k in fixed:
        c = [i for i, r in enumerate(rows) if r["media"] == k["media"]]
        if c:
            pinned.append(min(c, key=lambda i: abs(rows[i]["t"] - k["t"])))
    got = pick(rows, E, int(n * 2.2) + 3, o, pinned, banned, rng)
    new = [i for i in got if i not in pinned]
    if not new and not fixed:
        raise ValueError("No shots match these choices. Try including more people, days or file types.")
    job.begin("Checking the footage", len(new), len(new))
    it = _finish(rows, new, M, o, base, job)
    if job.cancelled():
        return None
    for x in it:       # shaky footage loses to steadier alternatives
        rows[x["i"]]["score"] = x["score"] - min(1.4, max(0, x["shake"] - 0.45) * 0.6)
    sub = [x["i"] for x in it] + pinned
    order = pick([rows[i] for i in sub], E[sub], n, o, range(len(it), len(sub)), banned)
    by = {x["i"]: x for x in it}
    chosen = fixed + [by[sub[j]] for j in order if sub[j] in by]
    chosen.sort(key=lambda x: x["when"])
    items = lay_out(chosen, o, beat)
    for x in items:
        x.pop("i", None)
    return items


def starred_documents():
    """Starred photos that look like a ticket or document: kept out of videos, so the user has to hear about it."""
    return db.q("""SELECT m.id,m.name FROM media m JOIN shots s ON s.media_id=m.id WHERE m.fav=1 AND m.kind='photo' AND m.missing=0
                   GROUP BY m.id HAVING MIN(s.junk)>? ORDER BY m.taken""", (JUNK,))


def _size(o):
    """Beats of the music, if any, and how many shots a video of this length needs."""
    length, beat = float(o.get("seconds") or 60), None
    if o.get("music") and o.get("sound") != "original":
        beat, total = beats(o["music"])
        length = min(length, total)
    return beat, max(3, round(length / PACE.get(o.get("pace"), 2.8)))


def _create(name, o, items):
    return db.run("INSERT INTO highlights(name,opts,items,created) VALUES(?,?,?,?)", (name, json.dumps(o), json.dumps(items), time.time()))


def plan(job, o, keep=(), hid=None, name=None):
    """Choose shots for a new video, or refresh an existing one around the pinned shots."""
    find_turned(job)
    old = db.one("SELECT * FROM highlights WHERE id=?", (hid,)) if hid else None
    items = choose(job, o, keep, json.loads(old["rejected"]) if old else [], np.random.default_rng() if old else None)
    if items is None:
        return
    if old:
        db.run("UPDATE highlights SET opts=?,items=?,name=? WHERE id=?", (json.dumps(o), json.dumps(items), name or old["name"], hid))
    else:
        hid = _create(name or o.get("title") or "My trip", o, items)
    job.result.update(id=hid, shots=len(items))
    job.phase = "Finished"


def check(o):
    if o.get("music") and not os.path.isfile(o["music"]):
        raise ValueError("The music file was not found")
    if not 5 <= float(o.get("seconds") or 60) <= 1200:
        raise ValueError("Choose a length between 5 seconds and 20 minutes")
    return o


# ---------- one video per friend ----------
class Part:
    """One person's share of a longer job: looks like a job to choose() and render(), reports to the real one."""
    def __init__(self, job, key, name, label):
        self.job, self.key, self.name, self.label = job, key, name, label
        self.result, self.total, self._done, self._phase, self.weight_done, self._l = {}, 0, 0, "", 0, threading.Lock()
        self.cancelled = job.cancelled

    def _tell(self):
        self.job.phase = f"{self.label}: {self._phase[:1].lower()}{self._phase[1:]}"
        self.job.note(self.key, self.job.phase, min(1, self._done / self.total) if self.total else 0)

    @property
    def phase(self):
        return self._phase

    @phase.setter
    def phase(self, v):
        self._phase, self.total, self._done = v, 0, 0
        self._tell()

    @property
    def done(self):
        return self._done

    @done.setter
    def done(self, v):
        self._done = v
        self._tell()

    def begin(self, phase, total, weight=0):
        self.phase, self.total = phase, total

    def step(self, weight=0, ok=True):
        with self._l:
            self.done += 1

    def note(self, key, name=None, frac=0):
        pass

    def problem(self, name, msg):
        self.job.problem(f"{self.name}: {name}", msg)


def _theirs(o, p):
    return {**o, "theme": "people", "people": [p], "leave_out": [x for x in o.get("leave_out") or [] if x != p]}


def footage(o, n):
    """How many separate shots each person has under these settings, and how many a video of n shots needs to be worth making."""
    rows, _, _ = candidates({**o, "theme": "people", "people": [], "leave_out": []}, PACE.get(o.get("pace"), 2.8))
    left, have, last = set(o.get("leave_out") or []), Counter(), {}
    for r in rows:
        for p in r["who"]:       # pick() keeps shots of one video 12 seconds apart
            k = (p, r["media"])
            if not left & (set(r["who"]) - {p}) and (k not in last or r["t"] - last[k] >= 12):
                have[p] += 1
                last[k] = r["t"]
    return have, max(3, -(-n // 2))


def for_friends(job, o, ids, make):
    """One project for each person, and the finished videos too if asked."""
    names = {p["id"]: p["name"] for p in db.q("SELECT id,name FROM people")}
    ids = [i for i in dict.fromkeys(ids) if i in names]
    job.result.update(unit="people", made=[], skipped=[])
    find_turned(job)
    job.phase = "Counting everyone's shots"
    size = _size(o)
    have, need = footage(o, size[1])
    job.begin("Choosing shots", len(ids), len(ids))
    title = (o.get("title") or "").strip()
    for k, p in enumerate(ids):
        if job.cancelled():
            return
        name, why, items = names[p], None, None
        part = Part(job, p, name, f"{name} ({k + 1} of {len(ids)})")
        own = {**_theirs(o, p), "title": (f"{title}: {name}" if title else name)[:80]}
        try:
            if have[p] >= need:
                items = choose(part, own, size=size)
                if items is None:
                    return
            if have[p] < need or len(items) < need:
                got = have[p] if have[p] < need else len(items)
                why = (f"{f'Only {got}' if got else 'No'} usable shot{'s' * (got != 1)}, and a video of this length needs at least {need}. "
                       "Try a shorter length or more files.")
        except ValueError as e:
            why = str(e)
        if why:
            job.result["skipped"].append({"name": name, "why": why})
            job.problem(name, why)
        else:
            hid = _create(own["title"], own, items)
            job.result["made"].append({"id": hid, "name": name, "video": False})
            if make:
                try:
                    reel.render(part, hid, False)
                    if not job.cancelled():
                        job.result["made"][-1]["video"] = True
                        job.result["dest"] = str(reel.OUT)
                except Exception as e:      # the project is saved, and the others still get theirs
                    job.problem(name, e)
        job.note(p)
        job.step(1, not why)
    job.phase = "Finished"


@router.post("/api/highlights/friends/check")
def friends_check(b: dict = Body()):
    o = check(b["opts"])
    have, need = footage(o, _size(o)[1])
    return {"need": need, "shots": dict(have)}


@router.post("/api/highlights/friends")
def friends(b: dict = Body()):
    o, ids, make = check(b["opts"]), [int(i) for i in b.get("people") or []], bool(b.get("make"))
    if not ids:
        raise ValueError("Tick at least one person")
    # shares its kind with the single version, so two of them never fight over the graphics card
    return jobs.start("reel" if make else "plan", "One video for each friend", lambda j: for_friends(j, o, ids, make)).public()


def swap(hid, k):
    """Replace one shot with the next best from the same part of the trip."""
    h = db.one("SELECT * FROM highlights WHERE id=?", (hid,))
    o, items, rej = json.loads(h["opts"]), json.loads(h["items"]), json.loads(h["rejected"])
    gone = items[k]
    rej.append([gone["media"], gone["t"]])
    base = PACE.get(o.get("pace"), 2.8)
    rows, E, M = candidates(o, base)
    o2 = {**o, "theme": o.get("theme", "mix") if o.get("theme") != "mix" else ("people" if gone["who"] else "environment")}
    for r in rows:
        r["score"] -= min(0.6, abs(r["when"] - gone["when"]) / 86400 * 0.35)
        r["fav"] &= abs(r["when"] - gone["when"]) < 43200
    have = []
    for j, it in enumerate(items):
        c = [i for i, r in enumerate(rows) if r["media"] == it["media"]]
        if j != k and c:
            have.append(min(c, key=lambda i: abs(rows[i]["t"] - it["t"])))
    got = [i for i in pick(rows, E, len(have) + 4, {**o2, "theme": o2["theme"]}, have, rej) if i not in have]
    if not got:
        raise ValueError("Nothing else fits your choices here")
    new = min(_finish(rows, got, M, o, base), key=lambda x: max(0, x["shake"] - 0.45) - x["score"] - 0.5 * rows[x["i"]]["fav"])
    new.pop("i")
    new["dur"] = min(gone["dur"], new.get("room", 99))
    items[k] = new
    save(hid, items, rej)
    return items


def save(hid, items, rejected=None):
    db.run("UPDATE highlights SET items=? WHERE id=?", (json.dumps(items), hid))
    if rejected is not None:
        db.run("UPDATE highlights SET rejected=? WHERE id=?", (json.dumps(rejected[-400:]), hid))


def public(h):
    h = dict(h)
    h["opts"], h["items"] = json.loads(h["opts"]), json.loads(h["items"])
    h.pop("rejected", None)
    stars = {m["id"] for m in db.q("SELECT id FROM media WHERE fav=1")}
    for it in h["items"]:
        it["fav"] = it["media"] in stars
    h["ready"] = bool(h["file"] and os.path.exists(h["file"]))
    h["preview"] = (DATA / "drafts" / f"{h['id']}.mp4").exists()
    return h
