import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade():
    op.create_table(
        "team_sessions",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("guild_id", sa.String(), nullable=False),
        sa.Column("owner_id", sa.String(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
    )
    op.create_index(
        "ix_active_team_owner",
        "team_sessions",
        ["guild_id", "owner_id"],
        unique=True,
        sqlite_where=sa.text("active = 1"),
    )
    op.create_table(
        "team_results",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("guild_id", sa.String(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("team_results")
    op.drop_table("team_sessions")
