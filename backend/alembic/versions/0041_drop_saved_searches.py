"""Smart albums are gone: drop saved_searches.

The feature was removed from the app. Its 12 entries were single-tag filters, 8 of them pointing at
tags deleted in a tag reorganization. downgrade recreates the table, empty.

Revision ID: 0041
Revises: 0040
"""
from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS saved_searches")


def downgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS saved_searches (
            id SERIAL PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT,
            filters JSONB NOT NULL DEFAULT '{}',
            sort TEXT NOT NULL DEFAULT 'taken_at_desc',
            pin_to_sidebar BOOLEAN NOT NULL DEFAULT false,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
