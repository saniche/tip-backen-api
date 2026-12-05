"""Job normalization v2: keep the raw posting apart from the summary and add typed job metadata.

Until now `jobs.summary` held the raw submitted posting text, which was then sent to matching and
tailoring. The raw text moves to `raw_content`; `summary` is reserved for the model-written summary
(left empty for jobs normalized before this revision). Requirement and desirable columns keep their
JSON type: new rows store typed criteria, old rows keep their legacy shape and are read through
`jobs.criteria`.
"""

import sqlalchemy as sa

from alembic import op

revision = "016_job_normalization_v2"
down_revision = "015_keycloak_users"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("jobs") as batch_op:
        batch_op.add_column(sa.Column("raw_content", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("salary_details", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("posting_language", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("seniority", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("employment_type", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("work_mode", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("normalization_version", sa.String(), nullable=True))
    op.execute("UPDATE jobs SET raw_content = summary, summary = NULL WHERE summary IS NOT NULL")


def downgrade() -> None:
    jobs = sa.table(
        "jobs",
        sa.column("id", sa.String()),
        sa.column("required", sa.JSON()),
        sa.column("desirable", sa.JSON()),
    )
    connection = op.get_bind()
    for row in connection.execute(sa.select(jobs.c.id, jobs.c.required, jobs.c.desirable)):
        updates = {}
        for column in ("required", "desirable"):
            criteria = getattr(row, column)
            if isinstance(criteria, list) and criteria and all(isinstance(item, dict) for item in criteria):
                updates[column] = {
                    "qualifications": [item["text"] for item in criteria if item.get("hard_constraint")],
                    "skills": [item["text"] for item in criteria if not item.get("hard_constraint")],
                }
        if updates:
            connection.execute(jobs.update().where(jobs.c.id == row.id).values(**updates))
    op.execute("UPDATE jobs SET summary = raw_content WHERE raw_content IS NOT NULL")
    with op.batch_alter_table("jobs") as batch_op:
        batch_op.drop_column("normalization_version")
        batch_op.drop_column("work_mode")
        batch_op.drop_column("employment_type")
        batch_op.drop_column("seniority")
        batch_op.drop_column("posting_language")
        batch_op.drop_column("salary_details")
        batch_op.drop_column("raw_content")
