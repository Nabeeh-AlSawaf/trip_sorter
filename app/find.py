"""Search by description: compares a sentence with the picture embeddings that rating already stored."""
import json, re, sys, threading, unicodedata
from functools import lru_cache
import numpy as np
import onnxruntime as ort
from fastapi import APIRouter, Body
import db, words
from config import CPU, MODELS
from highlights import JUNK, TASTE

router = APIRouter()
MODEL = "clip_text.onnx"
TEMPLATES = ("{}", "a photo of {}", "a picture of {}", "a snapshot of {} on a trip")
# Ordinary trip pictures. How well a picture fits all of these on average is its starting level: some pictures score
# high on any text, and video frames differ from photos, so only what a search adds on top of that level counts.
NEUTRAL = """sunset at the beach|a boat on the sea|city lights at night|fireworks|a monkey|a cat|a street food market|friends laughing together|
swimming in a pool|a waterfall in the jungle|a tall tower|a plate of rice and chicken|drinking coffee|the view from an airplane window|
waiting at the airport|a hotel room with a bed|driving on a highway|a train station|a bus|fish under water|a mosque with a dome|a staircase|
rain on the street|a rainbow|someone jumping|a birthday cake|a dog|a selfie|a portrait of a woman|a man with a beard|children playing|a concert|
people dancing|paintings in a museum|a garden with flowers|mountains in the clouds|palm trees|a roller coaster|a shopping mall|a printed document|
a brick wall|grass|stars in the sky|a motorcycle|a bridge over a river|ice cream|a red car|a crowded street|snow|people eating at a table""".replace("\n", "").split("|")
# Measured on labelled pictures: true matches score 0.13 to 0.4 (nine in ten above 0.19), the best wrong picture for a
# search with no match stays under 0.155 nine times in ten and reached 0.21.
SURE, MAYBE = 0.21, 0.16
LIKE_SURE, LIKE_MAYBE = 0.80, 0.70      # picture against picture is a different scale
GAP = 8.0
_net, _net_lock, _shots, _shots_lock = None, threading.Lock(), {"key": None}, threading.Lock()


# ---------- model and pictures ----------
def _session():
    global _net
    with _net_lock:
        if _net is None:
            if not (MODELS / MODEL).exists():
                raise RuntimeError(f"Search needs one more file. Copy {MODEL} into {MODELS}")
            so = ort.SessionOptions()
            so.intra_op_num_threads = max(1, CPU // 2)
            so.add_session_config_entry("session.intra_op.allow_spinning", "0")
            _net = ort.InferenceSession(str(MODELS / MODEL), so, providers=["CPUExecutionProvider"])
    return _net


def _unit(e):
    return e / (np.linalg.norm(e, axis=-1, keepdims=True) + 1e-9)


def _encode(texts):
    return _unit(np.concatenate([_session().run(None, {"ids": words.tokens(texts[a:a + 8])})[0] for a in range(0, len(texts), 8)]))


@lru_cache(256)
def describe(text):
    return _unit(_encode([t.format(text) for t in TEMPLATES]).mean(0))


@lru_cache(1)
def _neutral():
    return _encode(NEUTRAL).mean(0)


def shots():
    """All rated moments in memory: about 35 MB for 17,000. Reloaded only after they changed."""
    with _shots_lock:
        changes = db.con.total_changes
        if _shots.get("changes") != changes:       # something was written, not necessarily shots
            k = db.one("SELECT COUNT(*) n, MAX(id) last, TOTAL(good) good FROM shots")
            if k != _shots["key"]:
                rows = db.q("SELECT media_id,t,junk,good,emb FROM shots WHERE length(emb)=1024 ORDER BY media_id,t")
                _shots.update(key=k, media=np.array([r["media_id"] for r in rows], np.int64), t=np.array([r["t"] for r in rows], np.float32),
                              junk=np.array([r["junk"] for r in rows], np.float32), good=np.array([r["good"] for r in rows], np.float32),
                              E=np.frombuffer(b"".join(r["emb"] for r in rows), np.float16).reshape(-1, 512).astype(np.float32))
            _shots["changes"] = changes
        return dict(_shots)


# ---------- understanding the sentence ----------
def _fold(s):
    """Lower case without accents, one character for each character of s."""
    def one(c):
        d = unicodedata.normalize("NFD", c)
        return d[0] if len(d) > 1 and unicodedata.combining(d[1]) and (c < "\u1100" or "\u1e00" <= c < "\u2000") else c
    return "".join(map(one, s))


def _text(s):
    return " ".join(unicodedata.normalize("NFC", s).lower().replace("’", "'").split())


def _letter(c):
    return unicodedata.category(c)[0] in "LMN"


def _joined(c):
    """Scripts written without spaces, where a name can touch the next word."""
    return "\u0e00" <= c < "\u0f00" or "\u1780" <= c < "\u1800" or "\u3040" <= c < "\ua000" or "\uac00" <= c < "\ud7b0"


def _spots(text, name):
    """Places where name stands as a word of its own."""
    i = text.find(name)
    while name and i >= 0:
        j = i + len(name)
        if ((i == 0 or not _letter(text[i - 1]) or _joined(name[0])) and (j == len(text) or not _letter(text[j]) or _joined(name[-1]))):
            yield i, j
        i = text.find(name, i + 1)


ARTICLE = re.compile(r"(?:^|\s)(?:a|an|the|some|any|every|wild|baby|little|big|two|three|many|no)\s+$")
OWN = re.compile(r"(?:^|\s)(?:my|our|a|an|the)\s+$")
WITHOUT = re.compile(r"(?:^|\s)(?:without|not|except)\s+$")
ASK = re.compile(r"^(?:(?:please|show|find|me|all|the|any|my|some|search|for|look)\s+)*(?:photos?|pictures?|pics?|images?|videos?|clips?|shots?|moments?)\s+(?:of|with|where|from|showing)\s+")
LINK = {"and", "me", "us", "with", "without", "is", "are", "was", "were", "on", "in", "at", "of", "by", "or", "while", "when", "where", "who", "together", "&", "+", ",", "for", "to"}


def understand(q, literal=(), accept=()):
    """Splits "sam on a boat" into the person Sam and "a boat". A name that is also a word ("a fox") stays a word
    until the user says otherwise, and any name found can be turned back into a word."""
    text = _text(q)
    text = ASK.sub("", text)
    fold = _fold(text)
    who, out, offer, cut = [], [], [], []
    ppl = sorted(db.q("SELECT id,name FROM people"), key=lambda p: -len(p["name"]))
    for p in ppl:
        name = _fold(_text(p["name"]))
        for i, j in _spots(fold, name):
            if any(i < b and j > a for a, b in cut):
                continue
            if p["id"] in literal or (ARTICLE.search(text[:i]) and p["id"] not in accept):
                if p not in offer:
                    offer.append(p)
                cut.append((i, i))
                continue
            no = WITHOUT.search(text[:i])
            side = out if no else who
            if p not in side:
                side.append(p)
            if text[j:j + 2] == "'s" and not (j + 2 < len(text) and _letter(text[j + 2])):
                j += 2
            det = OWN.search(text[:i])
            cut.append((no.start() if no else det.start() if det else i, j))
        first = name.split(" ")[0]
        if first != name and len(first) > 2 and p not in who + out + offer:      # only the first name was typed
            for i, j in _spots(fold, first):
                if any(i < b and j > a for a, b in cut):
                    continue
                if p["id"] in accept:
                    who.append(p); cut.append((i, j))
                elif p not in offer:
                    offer.append(p)
                break
    if who or out:
        for a, b in sorted(cut, reverse=True):
            if b > a:
                text = text[:a] + " , " + text[b:]
        w = text.replace(",", " , ").split()
        while w and w[0] in LINK:
            w.pop(0)
        while w and w[-1] in LINK:
            w.pop()
        w = [x for k, x in enumerate(w) if not (x == "," or (x in ("and", "with", "&") and "," in w[k + 1:k + 2]))]
        text = " ".join(w)
    return text.strip(" ,"), who, out, [p for p in offer if p not in who + out]


def foreign(text):
    """Mostly letters the English text model has never learned to read."""
    let = [c for c in text if c.isalpha()]
    return sum(not unicodedata.name(c, "").startswith(("LATIN", "FULLWIDTH LATIN")) for c in let) > len(let) / 2


# ---------- searching ----------
def _where(f):
    m = sys.modules["__main__"]      # the running server; importing it by name would load it twice
    if not hasattr(m, "where"):
        import server as m
    return m.where(f)


def moments(t, s, low):
    """Best moments of one file, at least GAP seconds apart, in order of fit."""
    out = []
    for i in np.argsort(-s, kind="stable"):
        if len(out) == 3 or s[i] < low:
            break
        if all(abs(t[i] - x) >= GAP for x in out):
            out.append(round(float(t[i]), 2))
    return out


def _presence(ids):
    out = {}
    for r in db.q(f"SELECT media_id,segments FROM media_people WHERE person_id IN ({','.join(map(str, ids))})"):
        out.setdefault(r["media_id"], []).extend(json.loads(r["segments"]))
    return out


def _files(ids):
    if not ids:
        return {}
    m = sys.modules["__main__"]
    if not hasattr(m, "IS_PEOPLE"):
        import server as m
    rows = db.q(f"""SELECT m.id,m.name,m.kind,m.size,m.taken,m.w,m.h,m.duration,m.people_pct,m.human_pct,m.status,m.error,m.override,m.fav,COALESCE(m.turn,0) turn,
        CASE WHEN {m.IS_PEOPLE} THEN 'people' ELSE 'environment' END album,
        (SELECT group_concat(person_id||':'||round(pct,1)) FROM media_people x WHERE x.media_id=m.id) who
        FROM media m WHERE m.id IN ({','.join(map(str, ids))})""", {"thr": float(m.settings()["cameo_pct"])})
    for r in rows:
        r["who"] = sorted(([int(p), float(v)] for p, v in (x.split(":") for x in (r["who"] or "").split(",") if x)), key=lambda x: -x[1])
    return {r["id"]: r for r in rows}


@router.post("/api/find")
def find(b: dict = Body()):
    f = dict(b.get("filter") or {})
    q, like = str(b.get("q") or "")[:400], b.get("like")
    lim, off = max(1, min(1000, int(b.get("limit") or 60))), max(0, int(b.get("offset") or 0))
    text, who, out, offer = ("", [], [], []) if like else understand(q, b.get("literal") or (), b.get("accept") or ())
    ans = {"text": text, "with": who, "without": out, "offer": offer, "items": [], "total": 0, "sure": 0, "documents": 0, "problem": None}
    if not like and not any(map(_letter, text)) and not who and not out:
        ans["problem"] = "empty"
        return ans
    if text and foreign(text):
        ans["problem"] = "language"
        return ans
    if who:
        both = sorted({*map(int, f.get("include") or []), *(p["id"] for p in who)})
        f.update(include=both, mode="only" if f.get("mode") == "only" else "all" if len(both) > 1 else "any")
    if out:
        f["exclude"] = sorted({*map(int, f.get("exclude") or []), *(p["id"] for p in out)})
    S = shots()
    if not S["key"]["n"]:
        ans["problem"] = "unrated"
        return ans
    w, a = _where(f)
    ok = np.isin(S["media"], np.array([r["id"] for r in db.q(f"SELECT m.id FROM media m WHERE {w}", a)], np.int64))
    sure, maybe = SURE, MAYBE
    if like:
        mine = np.flatnonzero(S["media"] == int(like["media"]))
        if not len(mine):
            raise ValueError("This file has not been rated yet, so there is nothing to compare")
        me = mine[np.abs(S["t"][mine] - float(like.get("t") or 0)).argmin()]
        s = S["E"] @ S["E"][me]
        ok &= S["media"] != int(like["media"])
        sure, maybe = LIKE_SURE, LIKE_MAYBE
        papers = S["junk"][me] > JUNK
    elif text:
        v = describe(text)
        # a search close to the average one ("people") moves scores less than an unusual one ("galaxies"): even that out
        d = v - _neutral()
        s = S["E"] @ (d / np.linalg.norm(d))
        papers = bool((TASTE["junk"] @ v).max() > (TASTE["scene"] @ v).max() + 0.05)
    else:       # only names: everything with them, best looking first
        s, sure, maybe, papers = S["good"].copy(), -9.0, -9.0, False
    s = s.astype(np.float32)
    if not like and f.get("include"):       # the moment should show the person, not just the same video
        seen = _presence(map(int, f["include"]))
        for m in np.unique(S["media"][ok]).tolist():
            z = slice(*np.searchsorted(S["media"], [m, m + 1]))
            if m in seen:
                t = S["t"][z]
                s[z] -= (0.03 if text else 1) * ~np.any([(t > x - 1.5) & (t < y + 1.5) for x, y in seen[m]] or [np.ones(len(t), bool)], axis=0)
    paper = ok & (S["junk"] > JUNK)
    if not papers and not b.get("documents"):
        ok &= ~paper
    idx = np.flatnonzero(ok)
    if not len(idx):
        ans["documents"] = 0 if papers or b.get("documents") else len(np.unique(S["media"][paper & (s >= sure)]))
        return ans
    if text or like:       # next to a perfect match, a fair one is less certain
        top = float(s[idx].max())
        sure, maybe = max(sure, top * (0.6 if text else 0.9)), max(maybe, top * (0.45 if text else 0.8))
    if not papers and not b.get("documents"):
        ans["documents"] = len(np.unique(S["media"][paper & (s >= sure)]))
    med, at = np.unique(S["media"][idx], return_index=True)
    best = np.maximum.reduceat(s[idx], at)
    ends = np.r_[at[1:], len(idx)]
    order = np.argsort(-best, kind="stable")
    n1 = int((best >= sure).sum())
    order = order[:max(n1, min(int((best >= maybe).sum()), n1 + 80))]
    ans.update(total=len(order), sure=n1)
    pick = order[off:off + lim]
    info = _files([int(med[k]) for k in pick])
    for k in pick:
        r = info.get(int(med[k]))
        if not r:
            continue
        j = idx[at[k]:ends[k]]
        ms = moments(S["t"][j], s[j], max(maybe, float(best[k]) * (0.75 if text or like else 0))) if r["kind"] == "video" and (text or like) else [round(float(S["t"][j[s[j].argmax()]]), 2)]
        ans["items"].append({**r, "at": ms[0], "moments": ms, "score": round(float(best[k]), 4), "sure": bool(best[k] >= sure)})
    return ans


# ---------- the page before the first search ----------
PLACE = {"beach and sea": "at the beach", "mountains": "in the mountains", "sunset": "at sunset", "skyline": "in front of the skyline", "night city": "in the city at night",
         "street": "on the street", "food": "eating", "market": "at the market", "mosque or temple": "at a temple", "museum": "in a museum", "from the plane": "in a plane",
         "airport": "at the airport", "forest": "in the forest", "waterfall": "at a waterfall", "room": "in a hotel room", "in the car": "in the car", "theme park": "at a theme park",
         "animals": "with an animal", "mall": "in a shopping mall", "cafe": "in a cafe", "boat": "on a boat", "pool": "in a pool", "show": "at a concert", "garden": "in a garden"}
THING = {"beach and sea": "a beach", "mountains": "mountains and hills", "sunset": "sunset over the water", "skyline": "a city skyline", "night city": "city lights at night", "street": "a busy street",
         "food": "a plate of food", "market": "a street market", "mosque or temple": "a mosque or temple", "museum": "paintings in a museum", "from the plane": "the view from a plane",
         "forest": "a green forest", "waterfall": "a waterfall", "theme park": "a roller coaster", "animals": "an animal", "cafe": "drinking coffee", "boat": "a boat on the water",
         "pool": "a swimming pool", "people": "friends together", "show": "a concert", "fireworks": "fireworks", "garden": "flowers in a garden"}


def _warm():
    try:
        shots(); _neutral()
    except Exception:
        pass       # the search itself reports what is wrong


@router.get("/api/find")
def ready():
    n = db.one("SELECT COUNT(*) files, COALESCE(SUM(rated=1),0) rated FROM media WHERE missing=0 AND status='done'")
    have = (MODELS / MODEL).exists()
    if have and n["rated"]:
        threading.Thread(target=_warm, daemon=True).start()       # so the first search does not wait for the model
    ex = []
    for p in db.q("SELECT p.id,p.name FROM people p JOIN media_people x ON x.person_id=p.id GROUP BY p.id ORDER BY COUNT(*) DESC LIMIT 2"):
        r = [x["scene"] for x in db.q("SELECT s.scene, COUNT(DISTINCT s.media_id) n FROM shots s JOIN media_people x ON x.media_id=s.media_id WHERE x.person_id=? GROUP BY s.scene ORDER BY n DESC", (p["id"],))]
        r = [PLACE[x] for x in r if x in PLACE and PLACE[x] not in " ".join(ex)]
        ex += [f"{p['name']} {r[0]}"] if r else []
    sc = db.q("SELECT s.scene, COUNT(DISTINCT s.media_id) n FROM shots s JOIN media m ON m.id=s.media_id WHERE m.missing=0 GROUP BY s.scene ORDER BY n DESC")
    return {**n, "model": have, "file": MODEL, "folder": str(MODELS), "examples": [THING[r["scene"]] for r in sc if r["scene"] in THING][:6] + ex}
