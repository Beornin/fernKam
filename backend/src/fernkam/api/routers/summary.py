"""What is waiting for you: the counts behind the rail's badges and Home's queues.

Every number here is one the app already shows on its own page (File shoots, To do,
Wildlife Review, Tag Review, Face Review, Changed outside fernKam); this joins them so the shell asks once.
"""
from __future__ import annotations

from fastapi import APIRouter
from sqlalchemy import text

from fernkam.api.deps import DB
from fernkam.api.routers import backup, cull, outside_changes, tag_review, wildlife
from fernkam.api.routers.faces.suggestions import unassigned_count

router = APIRouter()


@router.get("")
async def summary(db: DB) -> dict:
    shoots = await cull.shoots(db)
    n = (await db.execute(text(f"""
        SELECT
          (SELECT count(*) FROM photos WHERE status = 1) AS photos,
          (SELECT count(DISTINCT pt.photo_id) FROM photo_tags pt JOIN tags t ON t.id = pt.tag_id
             WHERE t.path = 'To_do') AS todo,
          (SELECT id FROM tags WHERE path = 'To_do') AS todo_tag_id,
          (SELECT count(*) FROM photo_tags pt JOIN tags t ON t.id = pt.tag_id
             WHERE NOT t.is_person AND NOT t.is_fact AND pt.verified_at IS NULL) AS unverified,
          (SELECT count(*) FROM {tag_review.SUGGESTED}) AS suggestions
    """))).one()
    # The newest shoots waiting in the intake folder, each with a picture to show.
    latest = []
    for s in shoots[-6:][::-1]:
        cover = (await db.execute(text("""
            SELECT id FROM photos WHERE status = 1 AND media_type = 'image'
              AND (album_path = :b OR starts_with(album_path, :b || '/'))
            ORDER BY taken_at NULLS LAST, id LIMIT 1"""), {"b": s["shoot"]})).scalar()
        latest.append({**s, "cover": cover})
    backups = (await backup.list_backups())["backups"]
    return {
        **n._asdict(),
        # Counts that already have a page of their own come from that page's own code.
        "faces": (await unassigned_count(db))["count"],
        "wildlife": await wildlife.count_likely(db),
        "outside": (await outside_changes.count_outside_changes(db))["open"],
        "shoots": len(shoots),
        "shots": sum(s["shots"] for s in shoots),
        "latest_shoots": latest,
        "last_backup": {"date": backups[0]["date"], "time": backups[0]["time"]} if backups else None,
    }
