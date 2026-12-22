"""Track the exercise separately from its public course document revisions."""

from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    # Older runs have no verifiable appendix revision. Keep their evidence intact.
    op.add_column("runs", sa.Column("exercise_revision", sa.String(), nullable=True))


def downgrade():
    op.drop_column("runs", "exercise_revision")
