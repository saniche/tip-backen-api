"""Store the requested CV writing style on tailoring requests."""

import sqlalchemy as sa

from alembic import op

revision = "018_cv_style"
down_revision = "017_profile_session_profile"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("cv_requests") as batch_op:
        batch_op.add_column(sa.Column("cv_style", sa.String(), nullable=False, server_default="detailed"))


def downgrade() -> None:
    with op.batch_alter_table("cv_requests") as batch_op:
        batch_op.drop_column("cv_style")
