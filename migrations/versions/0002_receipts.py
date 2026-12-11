"""중복 상호작용 방지."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade():
    op.create_table(
        "receipts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("party_id", sa.String(), nullable=False),
        sa.Column("created", sa.Float(), nullable=False),
    )


def downgrade():
    op.drop_table("receipts")
