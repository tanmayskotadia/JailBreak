"""Keep Level 4 screening decisions for live turns and replays."""

from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "turns", sa.Column("input_classification", sa.String(), nullable=True)
    )


def downgrade():
    op.drop_column("turns", "input_classification")
