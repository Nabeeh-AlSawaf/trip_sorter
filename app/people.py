"""Who is who: grouping unknown faces, recognising named people, screen time."""
import json, threading
from collections import defaultdict
import numpy as np
import db
from config import settings

_lock = threading.RLock()
CLEAR = 0.4         # faces at least this good are shown for naming
MARGIN = 0.08       # how much better the best person must fit than the runner-up
UNCLEAR = 0.33      # above this, a face says more about blur than about who it is
ASK, ASK_BLURRY = 0.25, 0.34     # weaker resemblance than a match, but worth asking the user about


def _load(where, args=()):
    rows = db.q(f"""SELECT t.id,t.emb,t.quality,t.person_id,t.media_id,t.ignored,t.sim,m.kind FROM tracks t
                    JOIN media m ON m.id=t.media_id WHERE {where}""", args)
    if not rows:
        return rows, np.zeros((0, 512), np.float32)
    E = np.frombuffer(b"".join(r["emb"] for r in rows), np.float16).reshape(-1, 512).astype(np.float32)
    return rows, E / (np.linalg.norm(E, axis=1, keepdims=True) + 1e-9)


def _unclear():
    """The direction the network points to when it cannot make a face out (blur, turned away, hidden). Such faces
    all resemble each other, whoever they are, so they must not be grouped, matched or learned from."""
    _, E = _load("t.quality<0.3 ORDER BY t.quality LIMIT 5000")
    if len(E) < 200:
        return np.zeros(512, np.float32)
    m = E.mean(0)
    return m / np.linalg.norm(m)


def _readable(rows, E, m):
    ok = E @ m <= UNCLEAR if len(rows) else np.zeros(0, bool)
    return [r for r, k in zip(rows, ok) if k], E[ok], [r["id"] for r, k in zip(rows, ok) if not k]


def _scores(E, G, owner, pids, skip_self=False):
    """Similarity of every face to every person: the mean of that person's three closest known faces.
    Works for people who look different from photo to photo, where one average face does not."""
    S = E @ G.T
    if skip_self:
        np.fill_diagonal(S, -1)
    out = np.empty((len(E), len(pids)), np.float32)
    for j, p in enumerate(pids):
        s = S[:, owner == p]
        k = min(3, s.shape[1])
        out[:, j] = np.partition(s, -k, 1)[:, -k:].mean(1)
    return out


def doubtful(G, owner, sure):
    """Which of the user's own answers look like a slip: a small group filed under a name whose other faces it
    does not resemble. Happens when a row that mixed two people was saved as one."""
    odd = np.zeros(len(G), bool)
    for p in set(owner.tolist()):
        i = np.where(owner == p)[0]
        if len(i) < 5:
            continue
        lab = group(G[i], 0.22)
        names, size = np.unique(lab, return_counts=True)
        main = i[lab == names[size.argmax()]]
        for l in names[names != names[size.argmax()]]:
            g = i[lab == l]
            if len(g) <= len(main) / 2 and (G[g] @ G[main].T).mean() < 0.12:
                odd[g] = True
    # faces that fit another named person clearly better than the one they were given
    pids = [p for p in sorted(set(owner.tolist())) if (owner == p).sum() >= 5]
    if len(pids) > 1:
        S = G @ G.T
        np.fill_diagonal(S, 0)
        M = np.stack([S[:, owner == p].sum(1) / ((owner == p).sum() - (owner == p)) for p in pids], 1)
        mine = owner[:, None] == np.array(pids)
        other = np.where(mine, -1, M).max(1)
        odd |= mine.any(1) & (other > 0.28) & (other > np.where(mine, M, -1).max(1) + 0.08)
    return odd & ~sure


def _known(m=None):
    """Faces the user named, without the doubtful ones."""
    gal, G = _load("t.source='user' AND t.person_id IS NOT NULL AND t.quality>=0.25 ORDER BY t.quality DESC LIMIT 6000")
    gal, G, _ = _readable(gal, G, _unclear() if m is None else m)
    owner = np.array([r["person_id"] for r in gal], int)
    if not len(gal):
        return gal, G, owner, []
    odd = doubtful(G, owner, np.array([(r["sim"] or 0) >= 2 for r in gal]))
    return [r for r, o in zip(gal, odd) if not o], G[~odd], owner[~odd], [r["id"] for r, o in zip(gal, odd) if o]


def rematch():
    """Recognise named people in every face the user has not decided on. Near misses are kept as questions.
    Only the user's own answers count as known faces: learning from guesses snowballs into wrong matches."""
    thr = settings()["match_threshold"]
    m = _unclear()
    gal, G, owner, _ = _known(m)
    rows, E, blind = _readable(*_load("COALESCE(t.source,'')<>'user' AND t.ignored=0"), m)
    ups, asks = {}, {}
    if rows and gal:
        pids = sorted(set(owner.tolist()))
        col = {p: j for j, p in enumerate(pids)}
        at = {r["id"]: i for i, r in enumerate(rows)}
        block = np.zeros((len(rows), len(pids)), bool)
        for r in db.q("SELECT * FROM rejections"):
            if r["person_id"] in col and r["track_id"] in at:
                block[at[r["track_id"]], col[r["person_id"]]] = True
        # nobody is in the same photo twice
        there = {(r["media_id"], r["person_id"]) for r in db.q("""SELECT t.media_id,t.person_id FROM tracks t JOIN media m
                 ON m.id=t.media_id WHERE t.source='user' AND t.person_id IS NOT NULL AND m.kind='photo'""")}
        for i, r in enumerate(rows):
            if r["kind"] == "photo":
                for p in pids:
                    if (r["media_id"], p) in there:
                        block[i, col[p]] = True
        need = np.where(np.array([r["quality"] for r in rows]) >= CLEAR, thr, thr + 0.04)
        S = np.where(block, -1, _scores(E, G, owner, pids))
        best = S.argmax(1)
        top = S[np.arange(len(S)), best]
        second = np.partition(S, -2, 1)[:, -2] if len(pids) > 1 else np.full(len(S), -1.0)
        taken = set()
        for i in np.argsort(-top):
            key = (rows[i]["media_id"], best[i])
            if top[i] < need[i] or top[i] - second[i] < MARGIN or (rows[i]["kind"] == "photo" and key in taken):
                continue
            taken.add(key)
            ups[i] = (pids[best[i]], float(top[i]))
        # someone who resembles a group of unnamed faces more than anyone named is a new person, not a question
        left = [i for i in range(len(rows)) if i not in ups and rows[i]["quality"] >= CLEAR][:8000]
        lab = group(E[left]) if left else []
        own = np.full(len(rows), -1.0)
        for l in set(lab):
            g = np.array(left)[lab == l]
            if len(g) > 2:
                own[g] = ((E[g] @ E[g].T).sum(1) - 1) / (len(g) - 1)
                if (named := np.median(top[g])) < own[g].mean():
                    own[g] = np.maximum(own[g], named + 1)
        for i in range(len(rows)):
            if i not in ups and top[i] > own[i] and top[i] >= (ASK if rows[i]["quality"] >= CLEAR else ASK_BLURRY):
                asks[i] = (pids[best[i]], float(top[i]))
    with db.tx() as c:
        c.execute("UPDATE tracks SET person_id=NULL,source=NULL,sim=NULL WHERE COALESCE(source,'')<>'user'")
        c.execute("UPDATE tracks SET guess=NULL,guess_sim=NULL,unclear=0")
        c.executemany("UPDATE tracks SET unclear=1 WHERE id=?", [(i,) for i in blind])
        c.executemany("UPDATE tracks SET person_id=?,source='auto',sim=? WHERE id=?", [(p, s, rows[i]["id"]) for i, (p, s) in ups.items()])
        c.executemany("UPDATE tracks SET guess=?,guess_sim=? WHERE id=?", [(p, s, rows[i]["id"]) for i, (p, s) in asks.items()])


def group(E, thr=0.35):
    """Average-link grouping: a face joins a row only if it resembles the row as a whole, so rows stay pure."""
    n = len(E)
    S = E @ E.T
    np.fill_diagonal(S, -9)
    lab, size, alive = np.arange(n), np.ones(n), np.ones(n, bool)
    if n < 2:
        return lab
    nn = S.argmax(1)
    nv = S[np.arange(n), nn]
    while True:
        i = int(nv.argmax())
        if nv[i] < thr:
            return lab
        j = int(nn[i])
        w = (size[i] * S[i] + size[j] * S[j]) / (size[i] + size[j])
        w[~alive] = w[i] = w[j] = -9
        S[i] = S[:, i] = w
        S[j] = S[:, j] = -9
        alive[j] = False
        size[i] += size[j]
        lab[lab == j] = i
        nv[j] = -9
        nn[i], nv[i] = w.argmax(), w.max()
        for k in np.where(alive & ((nn == i) | (nn == j)))[0]:
            if k != i:
                nn[k], nv[k] = S[k].argmax(), S[k].max()
        up = alive & (w > nv)
        nn[up], nv[up] = i, w[up]


def cluster():
    """Group clear faces nobody has named and that resemble nobody named."""
    rows, E = _load(f"t.person_id IS NULL AND t.ignored=0 AND t.guess IS NULL AND t.unclear=0 AND t.quality>={CLEAR} ORDER BY t.quality DESC LIMIT 8000")
    lab = group(E)
    with db.tx() as c:
        c.execute("UPDATE tracks SET cluster=NULL")
        c.executemany("UPDATE tracks SET cluster=? WHERE id=?", [(int(l) + 1, r["id"]) for l, r in zip(lab, rows)])


def _segments(times, dt, bridge, end):
    """Merge sample times into [start, end] stretches, joining short gaps."""
    out = []
    for t in sorted(times):
        if out and t - out[-1][1] <= bridge + 1e-6:
            out[-1][1] = max(out[-1][1], t + dt)
        else:
            out.append([t, t + dt])
    return [[round(a, 2), round(min(b, end) if end else b, 2)] for a, b in out]


def stats(media_id=None):
    """Screen time per person per file. Seen = face visible, or the same body followed while turned away."""
    s = settings()
    bridge, follow = s["bridge_s"], s["body_follow_s"]
    w, a = ("AND media_id=?", (media_id,)) if media_id else ("", ())
    tr = defaultdict(list)
    for r in db.q(f"SELECT id,media_id,person_id,times FROM tracks WHERE person_id IS NOT NULL {w}", a):
        tr[r["media_id"]].append(r)
    bodies = defaultdict(list)
    for r in db.q(f"SELECT * FROM bodies WHERE 1 {w}", a):
        if r["media_id"] in tr:
            bodies[r["media_id"]].append(r)
    info = {r["id"]: r for r in db.q("SELECT id,kind,duration,sample_dt FROM media")}
    mp, tot = [], []
    for mid, ts in tr.items():
        m = info[mid]
        who = {t["id"]: t["person_id"] for t in ts}
        seen = defaultdict(set)
        for t in ts:
            seen[t["person_id"]].update(x[0] for x in json.loads(t["times"]))
        if m["kind"] == "photo":
            mp += [(mid, p, 0, 100, "[]") for p in seen]
            tot.append((100, 0, len(seen), mid))
            continue
        for b in bodies[mid]:
            fs = [(t, who.get(i)) for t, i in json.loads(b["faces"])]
            for t in json.loads(b["times"]):
                ft, p = min(fs, key=lambda f: abs(f[0] - t))
                if p and abs(ft - t) <= follow:
                    seen[p].add(t)
        dt, dur = m["sample_dt"] or 0.5, m["duration"] or 0
        every = set()
        for p, times in seen.items():
            seg = _segments(times, dt, bridge, dur)
            secs = sum(y - x for x, y in seg)
            mp.append((mid, p, secs, min(100, 100 * secs / dur) if dur else 100, json.dumps(seg)))
            every |= times
        secs = sum(y - x for x, y in _segments(every, dt, bridge, dur))
        tot.append((min(100, 100 * secs / dur) if dur else 100, secs, len(seen), mid))
    with db.tx() as c:
        c.execute(f"DELETE FROM media_people WHERE 1 {w}", a)
        c.execute("UPDATE media SET people_pct=0,people_secs=0,n_people=0" + (" WHERE id=?" if media_id else ""), a)
        c.executemany("INSERT INTO media_people VALUES(?,?,?,?,?)", mp)
        c.executemany("UPDATE media SET people_pct=?,people_secs=?,n_people=? WHERE id=?", tot)


def refresh():
    global _timer
    if _timer:
        _timer.cancel()
        _timer = None
    with _lock:
        rematch(); cluster(); stats()


def person(name):
    name = " ".join(name.split())[:60]
    if not name:
        raise ValueError("Enter a name")
    p = db.one("SELECT id FROM people WHERE name=?", (name,))
    return p["id"] if p else db.run("INSERT INTO people(name) VALUES(?)", (name,))


_undo, _timer = [], None


def _later():
    """Quick decisions are saved at once; the slower matching follows when the user pauses."""
    global _timer
    if _timer:
        _timer.cancel()
    _timer = threading.Timer(25, refresh)
    _timer.daemon = True
    _timer.start()


def decide(track_ids, action, pid=None):
    """One answer for a selection of faces: 'person' (they are pid), 'stranger', or 'not' (they are not pid)."""
    ids = [int(t) for t in track_ids]
    with _lock:
        marks = ",".join(map(str, ids)) or "0"
        before = db.q(f"SELECT id,person_id,source,sim,ignored,cluster,guess,guess_sim FROM tracks WHERE id IN ({marks})")
        denied = db.q(f"SELECT * FROM rejections WHERE track_id IN ({marks})")
        with db.tx() as c:
            if action == "person":
                c.executemany("DELETE FROM rejections WHERE track_id=? AND person_id=?", [(t, pid) for t in ids])
                # sim 2: confirmed twice, so stop listing it as doubtful
                c.executemany("""UPDATE tracks SET sim=CASE WHEN source='user' AND person_id=? THEN 2 ELSE 1 END, person_id=?,
                                 source='user',ignored=0,cluster=NULL,guess=NULL WHERE id=?""", [(pid, pid, t) for t in ids])
            elif action == "stranger":
                c.executemany("UPDATE tracks SET ignored=1,person_id=NULL,source=NULL,sim=NULL,cluster=NULL,guess=NULL WHERE id=?", [(t,) for t in ids])
            else:
                c.executemany("INSERT OR IGNORE INTO rejections VALUES(?,?)", [(t, pid) for t in ids])
                c.executemany("""UPDATE tracks SET guess=NULL, source=CASE WHEN person_id=? THEN NULL ELSE source END,
                                 person_id=CASE WHEN person_id=? THEN NULL ELSE person_id END WHERE id=?""", [(pid, pid, t) for t in ids])
        _undo.append((before, denied, ids))
        del _undo[:-30]
    _later()


def undo():
    with _lock:
        if not _undo:
            raise ValueError("Nothing to undo")
        before, denied, ids = _undo.pop()
        given = {r["person_id"] for r in db.q(f"SELECT DISTINCT person_id FROM tracks WHERE id IN ({','.join(map(str, ids))}) AND person_id IS NOT NULL")}
        with db.tx() as c:
            c.executemany("DELETE FROM rejections WHERE track_id=?", [(t,) for t in ids])
            c.executemany("INSERT OR IGNORE INTO rejections VALUES(?,?)", [(r["track_id"], r["person_id"]) for r in denied])
            c.executemany("UPDATE tracks SET person_id=:person_id,source=:source,sim=:sim,ignored=:ignored,cluster=:cluster,guess=:guess,guess_sim=:guess_sim WHERE id=:id", before)
            # a name that only existed for this answer goes too
            # matching may have added faces to it meanwhile. They were found by the answers taken back here, so they are free again
            c.executemany("""UPDATE tracks SET person_id=NULL,source=NULL,sim=NULL WHERE person_id=:p AND source='auto'
                AND NOT EXISTS(SELECT 1 FROM tracks u WHERE u.person_id=:p AND u.source='user')""", [{"p": p} for p in given])
            c.executemany("DELETE FROM people WHERE id=:p AND NOT EXISTS(SELECT 1 FROM tracks WHERE person_id=:p) AND NOT EXISTS(SELECT 1 FROM rejections WHERE person_id=:p)", [{"p": p} for p in given])
    _later()
    return len(ids)


def assign(track_ids, pid):
    decide(track_ids, "person", pid)
    refresh()


def reject(track_ids, pid):
    decide(track_ids, "not", pid)
    refresh()


def queue():
    """Everything waiting for a decision."""
    ask = db.q("""SELECT t.id,t.media_id,t.guess,t.guess_sim s FROM tracks t JOIN media m ON m.id=t.media_id
                  WHERE t.guess IS NOT NULL AND t.person_id IS NULL AND t.ignored=0 AND m.missing=0 ORDER BY t.guess_sim DESC""")
    by = defaultdict(list)
    for r in ask:
        by[r["guess"]].append([r["id"], r["media_id"]])
    rows = defaultdict(list)
    for r in db.q("""SELECT t.id,t.media_id,t.cluster FROM tracks t JOIN media m ON m.id=t.media_id
                     WHERE t.cluster IS NOT NULL AND t.person_id IS NULL AND t.ignored=0 AND m.missing=0 ORDER BY t.quality DESC"""):
        rows[r["cluster"]].append([r["id"], r["media_id"]])
    many = sorted((v for v in rows.values() if len(v) > 1), key=lambda v: (-len({m for _, m in v}), -len(v)))
    wrong = defaultdict(int)
    odd = _known()[3]
    for r in db.q(f"SELECT person_id p FROM tracks WHERE id IN ({','.join(map(str, odd)) or 0})"):
        wrong[r["p"]] += 1
    return {"unclear": db.one("SELECT COUNT(*) n FROM tracks t JOIN media m ON m.id=t.media_id WHERE t.unclear=1 AND m.missing=0")["n"], "check": sorted(wrong.items(), key=lambda x: -x[1]), "ask": [{"person": p, "faces": v} for p, v in sorted(by.items(), key=lambda x: -len(x[1]))],
            "rows": many, "single": [v[0] for v in rows.values() if len(v) == 1]}


def person_groups(pid):
    """Everyone filed under one name, sorted by who resembles whom. Undoes a merge of two people."""
    rows, E = _load("t.person_id=? AND m.missing=0 ORDER BY t.source='user' DESC, t.quality DESC LIMIT 6000", (pid,))
    clear, E, blind = _readable(rows, E, _unclear())
    lab = group(E, 0.22) if clear else []
    by = defaultdict(list)
    for r, l in zip(clear, lab):
        by[int(l)].append([r["id"], r["media_id"]])
    big = sorted((v for v in by.values() if len(v) > 2), key=len, reverse=True)
    rest = [f for v in by.values() if len(v) <= 2 for f in v]
    blind = set(blind)
    return {"groups": big, "rest": rest, "unclear": [[r["id"], r["media_id"]] for r in rows if r["id"] in blind]}


def split(pid, track_ids, name):
    """Give some of a person's faces to someone else. Faces the user named move for good. Those found by matching follow by
    themselves, because matching runs again. Only if there are no others do they count as the user's answer."""
    ids = [int(t) for t in track_ids]
    rows = db.q(f"SELECT id,source FROM tracks WHERE person_id=? AND id IN ({','.join(map(str, ids)) or 0})", (pid,))
    if not rows:
        raise ValueError("No faces selected")
    if not db.one("SELECT 1 FROM people WHERE id=?", (pid,)):
        raise ValueError("This person is not in the list any more")
    new = person(name)
    if new == pid:
        raise ValueError("Choose a different name for the faces you move")
    mine = [r["id"] for r in rows if r["source"] == "user"]
    decide(mine or [r["id"] for r in rows], "person", new)
    refresh()
    return {"id": new, "n": db.one("SELECT COUNT(*) n FROM tracks WHERE person_id=?", (new,))["n"]}


def person_faces(pid):
    """A person's faces, with the doubtful ones marked: named by the user but unlike the rest."""
    rows = db.q("SELECT t.id,t.media_id,t.source,t.sim FROM tracks t JOIN media m ON m.id=t.media_id WHERE t.person_id=? AND m.missing=0 ORDER BY t.sim", (pid,))
    odd = set(_known()[3])
    for r in rows:
        r["odd"] = r["id"] in odd
    return rows
