"""Groups of unknown people ("Unknown faces" in Face Review): list, rebuild, ignore-tiny."""
from __future__ import annotations

from fastapi import APIRouter, Query
from sqlalchemy import select, text, update

from fernkam.api.deps import DB
from fernkam.db.models.photos import Face, Tag

from ._helpers import face_scores, group_unknown

router = APIRouter()

COULD_BE = 0.2   # a group's faces are this sure to be someone, on average: their name is offered for the group


@router.post("/clusters/rebuild", response_model=dict)
async def rebuild_clusters(db: DB) -> dict:
    """Group the unknown faces again (a second or two; every sweep does it too)."""
    return {"clusters": await group_unknown(db)}


@router.get("/clusters")
async def list_clusters(
    db: DB,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=1000),
) -> dict:
    """The groups of faces that look like one person each, whoever was photographed on the most days first, and who
    each group could be."""
    rows = (await db.execute(text("""
        SELECT c.cluster_id, array_agg(f.id ORDER BY p.taken_at, f.id), array_agg(f.photo_id ORDER BY p.taken_at, f.id),
               count(DISTINCT coalesce(p.taken_at::date, DATE '-infinity')), count(*) OVER ()
        FROM face_clusters c JOIN faces f ON f.id = c.face_id AND f.status = 'unconfirmed' JOIN photos p ON p.id = f.photo_id
        GROUP BY c.cluster_id HAVING count(*) > 1 ORDER BY c.cluster_id OFFSET :offset LIMIT :limit
    """), {"offset": offset, "limit": limit})).all()
    s = await face_scores(db)
    at = {face: i for i, face in enumerate(s.ids)}
    clusters = []
    for cid, faces, photos, days, _ in rows:
        sure = [s.sure[at[f]] if f in at else None for f in faces]
        known = [x for x in sure if x is not None]
        j = int((sum(known) / len(known)).argmax()) if known else 0
        score = float(sum(x[j] for x in known) / len(known)) if known else 0.0
        clusters.append({"cluster_id": cid, "size": len(faces), "days": days,
                         "faces": [{"id": str(f), "photo_id": p, **({"score": round(float(x[j]), 2)} if x is not None and score >= COULD_BE else {})}
                                   for f, p, x in zip(faces, photos, sure)],
                         "suggested_person": {"person_id": int(s.people[j]), "score": round(score, 2)} if score >= COULD_BE else None})
    names = dict((await db.execute(select(Tag.id, Tag.name).where(
        Tag.id.in_({c["suggested_person"]["person_id"] for c in clusters if c["suggested_person"]})))).all())
    for c in clusters:
        if c["suggested_person"]:
            c["suggested_person"]["person_name"] = names.get(c["suggested_person"]["person_id"])
    total = rows[0][4] if rows else (await db.execute(text("""
        SELECT count(*) FROM (SELECT 1 FROM face_clusters c JOIN faces f ON f.id = c.face_id AND f.status = 'unconfirmed'
                              GROUP BY c.cluster_id HAVING count(*) > 1) t"""))).scalar_one()
    return {"clusters": clusters, "total": total}


@router.post("/ignore-tiny")
async def ignore_tiny_faces(
    db: DB,
    max_size: int = Query(50, ge=1),
) -> dict:
    """Mark all unconfirmed faces smaller than max_size (in either dimension)
    as ignored. Quick triage for unidentifiable junk crops."""
    result = await db.execute(
        update(Face)
        .where(Face.status == "unconfirmed")
        .where((Face.w < max_size) | (Face.h < max_size))
        .values(status="ignored", person_tag_id=None)
    )
    await db.commit()
    return {"ignored": result.rowcount, "max_size": max_size}
