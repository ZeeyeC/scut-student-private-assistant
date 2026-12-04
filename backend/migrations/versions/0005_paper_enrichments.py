"""Keep optional network metadata outside the versioned knowledge aggregate."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "paper_enrichments",
        sa.Column(
            "source_id", sa.String(),
            sa.ForeignKey("resources.id", ondelete="CASCADE"), primary_key=True,
        ),
        sa.Column("data", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("paper_enrichments")
