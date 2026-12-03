"""Associate profile-building sessions with their own profile."""

import sqlalchemy as sa

from alembic import op

revision = "017_profile_session_profile"
down_revision = "016_job_normalization_v2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("profile_sessions") as batch_op:
        batch_op.add_column(sa.Column("profile_id", sa.String(), nullable=True))
        batch_op.create_foreign_key("fk_profile_sessions_profile_id", "user_profiles", ["profile_id"], ["id"])


def downgrade() -> None:
    with op.batch_alter_table("profile_sessions") as batch_op:
        batch_op.drop_constraint("fk_profile_sessions_profile_id", type_="foreignkey")
        batch_op.drop_column("profile_id")
