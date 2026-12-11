"""Repair outdated application status check constraints."""

from alembic import op

revision = "019_application_status_checks"
down_revision = "018_cv_style"
branch_labels = None
depends_on = None

STATUS_CHECK = (
    "status IN ('NotStarted', 'Registered', 'Applied', 'Contacted', 'Screening', "
    "'Interview', 'OnHold', 'Closed', 'Rejected', 'Offered', 'Accepted')"
)


def upgrade() -> None:
    for table in ("application_journals", "application_status_history"):
        with op.batch_alter_table(table) as batch_op:
            batch_op.drop_constraint("applicationstatus", type_="check")
            batch_op.create_check_constraint("applicationstatus", STATUS_CHECK)


def downgrade() -> None:
    # Revision 009 already defines the full status set; keep the repaired constraints.
    pass
