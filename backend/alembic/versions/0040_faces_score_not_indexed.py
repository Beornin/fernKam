"""Faces: best_match_score leaves its index, so a score write can be a HOT update.

ix_faces_confirmed_by_score (confirmed_by, best_match_score) WHERE status = 'confirmed' held the
score, and Postgres only does a heap-only (HOT) update when no indexed column changes. Every score
write was therefore a full one: a new row version plus an entry in every index on faces, the three
HNSW ones included. The sweeps wrote 961,380 scores that way (599 s, 2.5 GB of WAL).

The score half of that index never served a query. The one reader of confirmed_by is the audit
queue (confirmed_by = 'auto' ORDER BY best_match_score ASC NULLS FIRST), and an ascending btree
can't give NULLS FIRST: it read the 17,879 'auto' entries through the first column and sorted
them (19 ms). The same read now goes through an index on confirmed_by alone.

Measured on a temp copy of 10,000 faces (btree indexes only): 0 of 10,000 updates were HOT
with the score indexed, 5,481 without it, and the first pass took 13 µs a row instead of 31.

Revision ID: 0040
Revises: 0039
"""
from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE INDEX IF NOT EXISTS ix_faces_confirmed_by ON faces (confirmed_by) WHERE status = 'confirmed'")
    op.execute("DROP INDEX IF EXISTS ix_faces_confirmed_by_score")


def downgrade() -> None:
    op.execute("CREATE INDEX IF NOT EXISTS ix_faces_confirmed_by_score ON faces (confirmed_by, best_match_score) WHERE status = 'confirmed'")
    op.execute("DROP INDEX IF EXISTS ix_faces_confirmed_by")
