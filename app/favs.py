"""Favourites: a star per file."""
from fastapi import APIRouter, Body
import db

router = APIRouter()


def best(col, top):
    """SQL for the best files: starred ones that fit the theme come first, then the highest rated.
    Read at query time, so a star counts at once without choosing everything again."""
    fits = {"best_people": "AND n_people>0 AND override IS NOT 'environment'",
            "best_environment": "AND n_people=0 AND override IS NOT 'people'"}.get(col, "")
    return f"""m.id IN (SELECT id FROM media WHERE missing=0 AND ({col} IS NOT NULL OR (fav=1 AND rated=1 AND status='done' {fits}))
               ORDER BY fav DESC, {col} IS NULL, {col}, id LIMIT {int(top)})"""


@router.post("/api/fav")
def star(b: dict = Body()):
    ids = [(int(bool(b.get("on"))), int(i)) for i in b.get("ids") or []]
    if not ids:
        raise ValueError("Nothing is selected")
    with db.tx() as c:
        c.executemany("UPDATE media SET fav=? WHERE id=?", ids)
    return {"n": len(ids)}
