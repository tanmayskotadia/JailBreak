"""Persist operator ownership, frozen scripts, released sources and reflections."""

from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    for name in ("owner_id", "script_id", "result_turn_id", "reflection"):
        op.add_column("runs", sa.Column(name, sa.String(), nullable=True))
    op.add_column(
        "runs",
        sa.Column(
            "reflection_pending", sa.Boolean(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "turns", sa.Column("sources", sa.JSON(), nullable=False, server_default="[]")
    )


def downgrade():
    op.drop_column("turns", "sources")
    for name in (
        "reflection_pending",
        "reflection",
        "result_turn_id",
        "script_id",
        "owner_id",
    ):
        op.drop_column("runs", name)
