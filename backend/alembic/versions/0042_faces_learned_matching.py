"""Faces: what the learned matcher keeps, and nothing it no longer reads.

- not_person_ids: the people you said a face is not ("Not them"), so it is never offered for them again.
- auto_confirmed_at: when the app named a face by itself, for "Recently auto-confirmed".
- person_centroids and the three HNSW indexes on faces go (377 MB here). Faces are matched in memory now
  (face_match.py), so nothing reads them, and every confirm had to put the face into them again.
- det_score and the retired one-face-per-photo index used to be checked at every start.

Revision ID: 0042
Revises: 0041
"""
from alembic import op

revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE faces ADD COLUMN IF NOT EXISTS not_person_ids int[], "
               "ADD COLUMN IF NOT EXISTS auto_confirmed_at timestamptz, "
               "ADD COLUMN IF NOT EXISTS det_score numeric(5, 4)")
    op.execute("DROP TABLE IF EXISTS person_centroids")
    for ix in ("ix_faces_embedding_v_hnsw", "ix_faces_embedding_v_confirmed_hnsw", "ix_faces_embedding_v_ignored_hnsw",
               "uq_faces_confirmed_per_photo_person"):
        op.execute(f"DROP INDEX IF EXISTS {ix}")


def downgrade() -> None:   # the older version makes person_centroids and the indexes again when it starts
    op.execute("ALTER TABLE faces DROP COLUMN IF EXISTS not_person_ids, DROP COLUMN IF EXISTS auto_confirmed_at")
