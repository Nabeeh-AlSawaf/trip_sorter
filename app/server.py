"""TripSorter local web server. Listens on this computer only."""
import json, mimetypes, os, subprocess, sys, time
from pathlib import Path
import launcher
if __name__ == "__main__":
    launcher.console_start()       # checks the library, so before db opens it
import psutil
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
import backup, cv2, db, desktop, dupes, engine, export, favs, find, governor, highlights, jobs, people, phone, reel, scan
from config import CPU, DATA, FACES, NO_WINDOW, PREVIEWS, THUMBS, extras, save_settings, settings, workers
from media import load_photo, save_jpg

PORT = launcher.PORT
HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(favs.router)
app.include_router(highlights.router)
app.include_router(find.router)
app.include_router(backup.router)
app.include_router(desktop.router)
backup.AFTER.append(dupes.recover)
backup.AFTER.append(lambda: find._shots.update(key=None))      # search keeps the pictures of the loaded library in memory
app.include_router(dupes.router)
app.include_router(phone.router)
phone.select = lambda b: select(b)


@app.middleware("http")
async def local_only(req: Request, nxt):
    """Other websites open in the browser must not be able to reach the library."""
    origin = req.headers.get("origin")
    if req.headers.get("host") not in HOSTS or (origin and origin.split("://")[-1] not in HOSTS):
        return JSONResponse({"detail": "Forbidden"}, 403)
    # a page of another site must not show TripSorter inside itself, where it could trick the user into clicking a button
    if req.headers.get("sec-fetch-site") in ("cross-site", "same-site") and req.headers.get("sec-fetch-dest") != "document":
        return JSONResponse({"detail": "Forbidden"}, 403)
    if req.method == "POST" and not req.headers.get("content-type", "").startswith("application/json"):
        return JSONResponse({"detail": "Forbidden"}, 403)
    return await nxt(req)


@app.exception_handler(ValueError)
@app.exception_handler(RuntimeError)
async def friendly(_, e):
    return JSONResponse({"detail": str(e)}, 400)


IS_PEOPLE = ("(m.override IS 'people' OR (m.override IS NULL AND "
             "((m.kind='photo' AND m.n_people>0) OR (m.kind='video' AND m.people_pct>0 AND m.people_pct>=:thr))))")


def where(f):
    """Turn the interface's filter into SQL."""
    a = {"thr": float(settings()["cameo_pct"])}
    w = ["m.missing=0"]
    album = f.get("album", "all")
    if album == "people":
        w += ["m.status='done'", IS_PEOPLE]
    elif album == "environment":
        w += ["m.status='done'", "NOT " + IS_PEOPLE]
    elif album == "cameo":
        w.append("m.kind='video' AND m.people_pct>0 AND m.people_pct<:thr")
    elif album == "empty":
        w.append("m.status='done' AND m.human_pct=0")
    elif album == "pending":
        w.append("m.status<>'done'")
    elif album == "best":
        col = {"people": "best_people", "environment": "best_environment"}.get(f.get("best_of"), "best_all")
        w.append(favs.best(col, f.get("top") or 100))
    elif album == "fav":
        w.append("m.fav=1")
    if f.get("kind") in ("photo", "video"):
        w.append("m.kind=:kind"); a["kind"] = f["kind"]
    lo, hi = float(f.get("min_pct") or 0), float(f.get("max_pct") if f.get("max_pct") is not None else 100)
    a.update(lo=lo, hi=hi)
    inc = [int(x) for x in f.get("include") or []]
    if inc:
        ex = [f"EXISTS(SELECT 1 FROM media_people x WHERE x.media_id=m.id AND x.person_id={p} AND x.pct BETWEEN :lo AND :hi)" for p in inc]
        w.append("(" + (" OR " if f.get("mode") == "any" else " AND ").join(ex) + ")")
        if f.get("mode") == "only":
            w.append(f"NOT EXISTS(SELECT 1 FROM media_people x WHERE x.media_id=m.id AND x.person_id NOT IN ({','.join(map(str, inc))}))")
    elif lo > 0 or hi < 100:
        w.append("m.people_pct BETWEEN :lo AND :hi")
    exc = [int(x) for x in f.get("exclude") or []]
    if exc:
        cameo = "AND (m.kind='photo' OR x.pct>=:thr)" if f.get("allow_cameo", True) else ""
        w.append(f"NOT EXISTS(SELECT 1 FROM media_people x WHERE x.media_id=m.id AND x.person_id IN ({','.join(map(str, exc))}) {cameo})")
    if f.get("tag"):
        w.append("EXISTS(SELECT 1 FROM tags g WHERE g.media_id=m.id AND g.label=:tag)"); a["tag"] = f["tag"]
    if f.get("q"):
        w.append("instr(lower(m.path), lower(:q))>0"); a["q"] = f["q"]
    for k, op, add in (("from", ">=", 0), ("to", "<", 86400)):
        if f.get(k):
            a[k] = time.mktime(time.strptime(f[k], "%Y-%m-%d")) + add
            w.append(f"m.taken{op}:{k}")
    return " AND ".join(w), a


SORT = {"new": "m.taken DESC, m.id", "old": "m.taken, m.id", "big": "m.size DESC, m.id",
        "most": "m.people_pct DESC, m.id", "least": "m.people_pct, m.id", "long": "m.duration DESC, m.id"}


def select(body):
    """Rows chosen either by explicit ids or by a filter."""
    ids = body.get("ids")
    if ids:
        w, a = f"m.id IN ({','.join(str(int(i)) for i in ids)}) AND m.missing=0", {"thr": float(settings()["cameo_pct"])}
    else:
        w, a = where(body.get("filter") or {})
    return db.q(f"SELECT m.*, CASE WHEN {IS_PEOPLE} THEN 'people' ELSE 'environment' END album FROM media m WHERE {w}", a)


@app.post("/api/search")
def search(b: dict = Body()):
    w, a = where(b.get("filter") or {})
    tot = db.one(f"SELECT COUNT(*) n, COALESCE(SUM(size),0) size, COALESCE(SUM(duration),0) dur, COALESCE(SUM(kind='video'),0) videos FROM media m WHERE {w}", a)
    a.update(lim=min(500, int(b.get("limit", 120))), off=int(b.get("offset", 0)))
    rows = db.q(f"""SELECT m.id,m.name,m.kind,m.size,m.taken,m.w,m.h,m.duration,m.people_pct,m.human_pct,m.status,m.error,m.override,m.fav,
        CASE WHEN {IS_PEOPLE} THEN 'people' ELSE 'environment' END album,
        (SELECT group_concat(person_id||':'||round(pct,1)) FROM media_people x WHERE x.media_id=m.id) who
        FROM media m WHERE {w} ORDER BY {"m.fav DESC," if (b.get('filter') or {}).get('album') == 'best' else ""} {SORT.get((b.get('filter') or {}).get('sort'), SORT['new'])} LIMIT :lim OFFSET :off""", a)
    for r in rows:
        r["who"] = sorted(([int(p), float(v)] for p, v in (x.split(":") for x in (r["who"] or "").split(",") if x)), key=lambda x: -x[1])
    return {"total": tot, "items": rows}


@app.get("/api/summary")
def summary():
    counts = {}
    for k in ("all", "best", "fav", "people", "environment", "cameo", "empty", "pending"):
        w, a = where({"album": k})
        counts[k] = db.one(f"SELECT COUNT(*) n FROM media m WHERE {w}", a)["n"]
    ppl = db.q("""SELECT p.id,p.name,COUNT(x.media_id) files, COALESCE(SUM(x.secs),0) secs,
        COALESCE((SELECT id FROM tracks c WHERE c.id=p.cover AND c.person_id=p.id),(SELECT id FROM tracks t WHERE t.person_id=p.id ORDER BY (source='user') DESC, quality DESC LIMIT 1)) cover
        FROM people p LEFT JOIN (media_people x JOIN media m ON m.id=x.media_id AND m.missing=0) ON x.person_id=p.id GROUP BY p.id ORDER BY files DESC, p.name""")
    unk = db.one("SELECT COUNT(*) n FROM tracks t JOIN media m ON m.id=t.media_id WHERE (t.cluster IS NOT NULL OR t.guess IS NOT NULL) AND t.person_id IS NULL AND t.ignored=0 AND m.missing=0")["n"]
    return {"counts": counts, "people": ppl, "unknown_faces": unk, "roots": [r["path"] for r in db.q("SELECT path FROM roots")],
            "tags": db.q("SELECT g.label, COUNT(*) n FROM tags g JOIN media m ON m.id=g.media_id WHERE m.missing=0 GROUP BY g.label ORDER BY n DESC"),
            "settings": settings(), "extras": extras()}


@app.get("/api/media/{i}")
def detail(i: int):
    rows = select({"ids": [i]})
    if not rows:
        raise HTTPException(404, "File not found")
    m = rows[0]
    m["people"] = db.q("SELECT p.id,p.name,x.secs,x.pct,x.segments FROM media_people x JOIN people p ON p.id=x.person_id WHERE x.media_id=? ORDER BY x.pct DESC", (i,))
    for p in m["people"]:
        p["segments"] = json.loads(p["segments"])
    m["faces"] = db.q("SELECT id,person_id,source,sim,quality,ignored FROM tracks WHERE media_id=? ORDER BY quality DESC LIMIT 60", (i,))
    m["tags"] = db.q("SELECT label,pct FROM tags WHERE media_id=? ORDER BY pct DESC", (i,))
    return m


# ---------- highlights ----------
@app.get("/api/highlights")
def highlight_list():
    n = db.one("SELECT COUNT(*) n, COALESCE(SUM(rated=1),0) rated FROM media WHERE missing=0 AND status='done'")
    d = db.one("SELECT MIN(taken) a, MAX(taken) b FROM media WHERE missing=0 AND status='done' AND rated=1")
    return {"files": n["n"], "rated": n["rated"], "first": d["a"], "last": d["b"],
            "starred_documents": highlights.starred_documents(),
            "items": [highlights.public(h) for h in db.q("SELECT * FROM highlights ORDER BY id DESC")]}


@app.post("/api/highlights/rate")
def highlight_rate(b: dict = Body()):
    if not extras()["rate"]:
        highlights.net()       # says which file is missing
    return jobs.start("rate", "Rate shots", highlights.rate).public()


_check = highlights.check


@app.post("/api/highlights/plan")
def highlight_plan(b: dict = Body()):
    o = _check(b["opts"])
    return jobs.start("plan", "Choose shots", lambda j: highlights.plan(j, o, b.get("keep") or [], b.get("id"), b.get("name"))).public()


@app.post("/api/highlights/{i}/save")
def highlight_save(i: int, b: dict = Body()):
    h = db.one("SELECT * FROM highlights WHERE id=?", (i,))
    if not h:
        raise HTTPException(404, "Not found")
    if b.get("items"):
        items = b["items"]
        if b.get("opts") and b.get("relay"):
            o = _check(b["opts"])
            beat = highlights.beats(o["music"])[0] if o.get("music") and o.get("sound") != "original" else None
            items = highlights.lay_out(items, o, beat)
        highlights.save(i, items)
    if b.get("opts"):
        db.run("UPDATE highlights SET opts=? WHERE id=?", (json.dumps(_check(b["opts"])), i))
    if (b.get("name") or "").strip():
        db.run("UPDATE highlights SET name=? WHERE id=?", (b["name"].strip()[:80], i))
    return highlights.public(db.one("SELECT * FROM highlights WHERE id=?", (i,)))


@app.post("/api/highlights/{i}/swap")
def highlight_swap(i: int, b: dict = Body()):
    return {"items": highlights.swap(i, int(b["index"]))}


@app.post("/api/highlights/{i}/turn")
def highlight_turn(i: int, b: dict = Body()):
    h = highlights.public(db.one("SELECT * FROM highlights WHERE id=?", (i,)))
    it = h["items"][int(b["index"])]
    it["turn"] = ((it.get("turn") or 0) + 90) % 360
    db.run("UPDATE media SET turn=? WHERE id=?", (it["turn"], it["media"]))      # remembered for other videos
    highlights.save(i, h["items"])
    return {"items": h["items"]}


@app.post("/api/highlights/{i}/render")
def highlight_render(i: int, b: dict = Body()):
    dupes.guard()
    draft = bool(b.get("draft"))
    return jobs.start("reel", "Preview highlights" if draft else "Make highlight video", lambda j: reel.render(j, i, draft)).public()


@app.post("/api/highlights/{i}/delete")
def highlight_delete(i: int, b: dict = Body()):
    db.run("DELETE FROM highlights WHERE id=?", (i,))
    (DATA / "drafts" / f"{i}.mp4").unlink(missing_ok=True)
    return {}


@app.get("/highlight/{i}")
def highlight_file(i: int, draft: int = 0):
    h = db.one("SELECT file FROM highlights WHERE id=?", (i,))
    p = DATA / "drafts" / f"{i}.mp4" if draft else Path(h["file"]) if h and h["file"] else None
    if not p or not p.exists():
        raise HTTPException(404, "File not found")
    return FileResponse(p, media_type="video/mp4", headers={"Cache-Control": "no-cache"})


@app.get("/shot/{i}/{t}")
def shot(i: int, t: float, turn: int = 0):
    d = DATA / "shots"
    d.mkdir(exist_ok=True)
    p = d / f"{i}_{t:.2f}_{turn % 360}.jpg"
    if not p.exists():
        m = db.one("SELECT * FROM media WHERE id=?", (i,))
        if not m:
            raise HTTPException(404, "File not found")
        save_jpg(p, cv2.cvtColor(reel.still(m, t, turn % 360), cv2.COLOR_RGB2BGR), 480, 84)
    return FileResponse(p, headers=IMG)


@app.post("/api/override")
def override(b: dict = Body()):
    v = b.get("album") if b.get("album") in ("people", "environment") else None
    ids = [r["id"] for r in select(b)]
    with db.tx() as c:
        c.executemany("UPDATE media SET override=? WHERE id=?", [(v, i) for i in ids])
    return {"n": len(ids)}


# ---------- people ----------
@app.get("/api/faces")
def faces_waiting():
    return people.queue()


@app.post("/api/faces/decide")
def decide(b: dict = Body()):
    """Applies one answer to the selected faces."""
    action, ids = b.get("action"), b.get("tracks") or []
    if action not in ("person", "stranger", "not") or not ids:
        raise ValueError("No faces selected")
    pid = people.person(b["name"]) if action == "person" else int(b["person"]) if action == "not" else None
    people.decide(ids, action, pid)
    return {"id": pid}


@app.post("/api/faces/undo")
def undo(b: dict = Body()):
    n = people.undo()
    if b.get("now"):
        people.refresh()
    return {"n": n}


@app.get("/api/people/{p}/groups")
def person_groups(p: int):
    return people.person_groups(p)


@app.post("/api/people/{p}/split")
def split(p: int, b: dict = Body()):
    return people.split(p, b.get("tracks") or [], str(b.get("name") or ""))


@app.post("/api/people/assign")
def assign(b: dict = Body()):
    pid = people.person(b["name"])
    ids = [int(x) for x in b.get("tracks") or []]
    if not ids:
        raise ValueError("No faces selected")
    people.assign(ids, pid)
    return {"id": pid}


@app.post("/api/people/reject")
def reject(b: dict = Body()):
    people.reject([int(x) for x in b["tracks"]], int(b["person"]))
    return {}


@app.get("/api/people/{p}/faces")
def person_faces(p: int):
    return people.person_faces(p)


@app.post("/api/people/{p}/rename")
def rename(p: int, b: dict = Body()):
    name = " ".join(b["name"].split())[:60]
    if not name:
        raise ValueError("Enter a name")
    other = db.one("SELECT id FROM people WHERE name=? AND id<>?", (name, p))
    if other:     # same name as someone else: merge the two
        backup.first()
        with db.tx() as c:
            c.execute("UPDATE tracks SET person_id=? WHERE person_id=?", (other["id"], p))
            c.execute("DELETE FROM people WHERE id=?", (p,))
        people.refresh()
        return {"id": other["id"]}
    db.run("UPDATE people SET name=? WHERE id=?", (name, p))
    return {"id": p}


@app.post("/api/people/{p}/cover")
def cover(p: int, b: dict = Body()):
    db.run("UPDATE people SET cover=? WHERE id=?", (int(b["track"]), p))
    return {}


@app.post("/api/people/{p}/delete")
def forget(p: int, b: dict = Body()):
    backup.first()
    with db.tx() as c:
        c.execute("UPDATE tracks SET person_id=NULL,source=NULL,sim=NULL WHERE person_id=?", (p,))
        c.execute("DELETE FROM people WHERE id=?", (p,))
    people.refresh()
    return {}


# ---------- library, jobs, settings ----------
@app.post("/api/roots/add")
def add_root(b: dict = Body()):
    p = b["path"].strip().strip('"').strip()
    if not p:       # would otherwise mean TripSorter's own folder
        raise ValueError("Paste the path of a folder first")
    p = os.path.abspath(p)
    if not os.path.isdir(p):
        raise ValueError("That folder does not exist")
    for r in db.q("SELECT path FROM roots"):
        a, c = os.path.normcase(p), os.path.normcase(r["path"])
        if a == c or a.startswith(c.rstrip(os.sep) + os.sep) or c.startswith(a.rstrip(os.sep) + os.sep):
            raise ValueError(f"Overlaps a folder already in the library: {r['path']}")
    db.run("INSERT INTO roots VALUES(?)", (p,))
    return {"path": p}


@app.post("/api/roots/remove")
def remove_root(b: dict = Body()):
    if any(j.state == "running" for j in jobs.jobs.values()):
        raise RuntimeError("Wait for the running job to finish first")
    backup.first()
    db.run("DELETE FROM media WHERE root=?", (b["path"],))
    db.run("DELETE FROM roots WHERE path=?", (b["path"],))
    people.refresh()
    return {}


@app.post("/api/scan")
def start_scan(b: dict = Body()):
    dupes.guard()
    if not db.q("SELECT 1 FROM roots"):
        raise RuntimeError("Add a folder first")
    if b.get("all"):
        backup.first()      # names move over to the faces found this time, which can come out differently
        db.run("UPDATE media SET status='new'")
    return jobs.start("scan", "Scan library", lambda j: scan.scan(j, True)).public()


@app.post("/api/regroup")
def regroup(b: dict = Body()):
    people.refresh()
    return {}


@app.post("/api/export")
def start_export(b: dict = Body()):
    dupes.guard()
    o = b["options"]
    v, p = o["videos"], o["photos"]
    if (o["layout"] not in ("albums", "person", "source", "flat") or v["mode"] not in ("original", "encode")
            or p["mode"] not in ("original", "fit")
            or (v["mode"] == "encode" and (v.get("codec") not in export.ENC or v.get("quality") not in export.LEVELS))):
        raise ValueError("Unknown export option")
    if p["mode"] == "fit" and not 0.2 <= float(p.get("max_mb") or 0) <= 100:
        raise ValueError("Photo size limit must be between 0.2 and 100 MB")
    if not (b.get("dest") or "").strip():
        raise ValueError("Choose a destination folder")
    dest = os.path.abspath(b["dest"].strip().strip('"'))
    for r in db.q("SELECT path FROM roots"):
        a, c = os.path.normcase(r["path"]).rstrip(os.sep), os.path.normcase(dest).rstrip(os.sep)
        if a == c or a.startswith(c + os.sep):
            raise ValueError("Choose a destination that does not contain your originals")
    inside = os.path.normcase(dest).rstrip(os.sep) + os.sep
    if any(os.path.normcase(m["path"]).startswith(inside) for m in db.q("SELECT path FROM media WHERE missing=0")):      # the next scan skips an export folder
        raise ValueError("This folder holds originals from your library. Choose another folder, or make a new one in it")
    items = select(b)
    if not items:
        raise ValueError("Nothing is selected")
    return jobs.start("export", f"Export {len(items):,} files", lambda j: export.Exporter(j, items, dest, o).run()).public()


@app.get("/api/jobs")
def job_list():
    return [j.public() for j in reversed(list(jobs.jobs.values()))][:20]


@app.post("/api/jobs/{i}/cancel")
def cancel(i: int, b: dict = Body()):
    if i in jobs.jobs:
        jobs.jobs[i].cancel()
    return {}


_gpu = {"t": 0, "v": None}


@app.get("/api/system")
def system():
    if time.time() - _gpu["t"] > 1.5:
        _gpu["t"] = time.time()
        try:
            r = subprocess.run(["nvidia-smi", "--query-gpu=name,utilization.gpu,utilization.encoder,utilization.decoder,memory.used,memory.total,temperature.gpu",
                                "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5, creationflags=NO_WINDOW)
            v = [x.strip() for x in r.stdout.splitlines()[0].split(",")]
            num = lambda x: float(x) if x.replace(".", "").isdigit() else 0
            _gpu["v"] = {"name": v[0], **dict(zip(("cuda", "encode", "decode", "mem", "mem_total", "temp"), map(num, v[1:])))}
        except Exception:
            _gpu["v"] = None
    mem = psutil.virtual_memory()
    return {"cpu": psutil.cpu_percent(), "threads": CPU, "ram": mem.used / 1e9, "ram_total": mem.total / 1e9, "gpu": _gpu["v"],
            "ai": engine.pool.device or engine.best_provider(),
            "workers": workers(), "governor": governor.state}


@app.post("/api/settings")
def set_settings(b: dict = Body()):
    old, new = settings(), save_settings(b)
    governor.apply()
    if old["match_threshold"] != new["match_threshold"]:
        people.refresh()
    elif any(old[k] != new[k] for k in ("bridge_s", "body_follow_s")):
        people.stats()
    return new


@app.post("/api/pick")
def pick(b: dict = Body()):
    """The normal Windows folder dialog."""
    code = ("import sys,tkinter as t;from tkinter import filedialog as f;r=t.Tk();r.withdraw();r.attributes('-topmost',1);"
            "sys.stdout.buffer.write((f.askopenfilename(parent=r,filetypes=[('Music','*.mp3 *.m4a *.wav *.flac *.ogg *.aac *.opus *.wma')]) "
            "if len(sys.argv)>1 else f.askdirectory(parent=r)).encode('utf8'))")
    r = subprocess.run([sys.executable, "-c", code, *(["music"] if b.get("music") else [])], capture_output=True, creationflags=NO_WINDOW)
    if r.returncode and sys.platform == "win32" and not b.get("music"):
        ps = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8;Add-Type -A System.Windows.Forms;$o=New-Object Windows.Forms.Form -P @{TopMost=$true};"
              "$d=New-Object Windows.Forms.FolderBrowserDialog;if($d.ShowDialog($o) -eq 'OK'){[Console]::Write($d.SelectedPath)}")
        r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps], capture_output=True, creationflags=NO_WINDOW)
    if r.returncode:
        raise RuntimeError("The folder window could not open. Paste the folder path instead.")
    p = r.stdout.decode("utf8")
    return {"path": os.path.normpath(p) if p else ""}


@app.post("/api/reveal")
def reveal(b: dict = Body()):
    p = b.get("path") if b.get("path") in {j.result.get("dest") for j in jobs.jobs.values()} else None
    m = db.one("SELECT path FROM media WHERE id=?", (b.get("id"),))
    h = db.one("SELECT file FROM highlights WHERE id=? AND file IS NOT NULL", (b.get("highlight"),))
    if sys.platform == "win32" and (p or m or h):
        if p:
            os.startfile(p)
        elif b.get("highlight") and h:
            subprocess.Popen(f'explorer /select,"{h["file"]}"')
        elif b.get("play"):
            os.startfile(m["path"])
        else:
            subprocess.Popen(f'explorer /select,"{m["path"]}"')
    return {}


# ---------- files ----------
IMG = {"Cache-Control": "max-age=300"}


@app.get("/thumb/{i}")
def thumb(i: int):
    p = THUMBS / f"{i}.jpg"
    return FileResponse(p, headers=IMG) if p.exists() else JSONResponse({}, 404)


@app.get("/face/{i}")
def face(i: int):
    p = FACES / f"{i}.jpg"
    return FileResponse(p, headers=IMG) if p.exists() else JSONResponse({}, 404)


@app.get("/preview/{i}")
def preview(i: int):
    p = PREVIEWS / f"{i}.jpg"
    if not p.exists():
        m = db.one("SELECT path FROM media WHERE id=? AND kind='photo'", (i,))
        if not m or not os.path.exists(m["path"]):
            raise HTTPException(404, "File not found")
        save_jpg(p, load_photo(m["path"], 2560)[0], 2560, 90)
    return FileResponse(p, headers=IMG)


@app.get("/video/{i}")
def video(i: int):
    m = db.one("SELECT path FROM media WHERE id=? AND kind='video'", (i,))
    if not m or not os.path.exists(m["path"]):
        raise HTTPException(404, "File not found")
    return FileResponse(m["path"], media_type=mimetypes.guess_type(m["path"])[0] or "video/mp4")


@app.get("/static/{name}")
def static(name: str):
    p = Path(__file__).parent / "static" / name
    if Path(name).name != name or p.suffix not in (".js", ".css") or not p.exists():
        raise HTTPException(404, "File not found")
    return FileResponse(p, headers={"Cache-Control": "no-store"})


@app.get("/")
def home():
    return FileResponse(Path(__file__).parent / "static" / "index.html", headers={"Cache-Control": "no-store"})


def prepare():
    """What runs once before the first page, whichever way TripSorter was started."""
    governor.start()
    backup.upgrade()
    try:
        dupes.recover()      # also settles a move that was cut off
    except OSError as e:     # its second record cannot be read or written: the library still has the first, so start anyway
        print("Record of moved files:", e)
    backup.after_rescue()
    backup.start()


if __name__ == "__main__":
    launcher.console(app, prepare)
