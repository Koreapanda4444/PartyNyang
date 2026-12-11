"""자동 삭제를 끈 경우에도 모든 리마인더를 추적."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade():
    op.create_table(
        "reminders",
        sa.Column("message_id", sa.String(), primary_key=True),
        sa.Column("party_id", sa.String(), nullable=False),
        sa.Column("channel_id", sa.String(), nullable=False),
    )
    op.create_index("ix_reminders_party_id", "reminders", ["party_id"])


def downgrade():
    op.drop_table("reminders")
