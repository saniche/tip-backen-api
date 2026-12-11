import ast
import json
import os
import shutil
import sqlite3
import subprocess
import sysconfig
import tempfile
import uuid
from pathlib import Path

import pytest


def _alembic_command():
    executable = shutil.which("alembic")
    if executable:
        return [executable]

    script_directories = [Path(sysconfig.get_path("scripts"))]
    if os.name == "nt":
        script_directories.append(Path(sysconfig.get_path("scripts", scheme="nt_user")))
    executable_name = "alembic.exe" if os.name == "nt" else "alembic"
    for directory in script_directories:
        candidate = directory / executable_name
        if candidate.is_file():
            return [str(candidate)]
    raise FileNotFoundError("Alembic command-line script is not installed")


def _run_alembic(environment, *args):
    return subprocess.run(
        [*_alembic_command(), *args],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )


def test_migration_chain_is_complete():
    versions = sorted(Path("alembic/versions").glob("*.py"))
    names = [path.name for path in versions]
    assert "001_initial_schema.py" in names
    assert "002_jobs_and_interests.py" in names
    assert "003_matching_reports.py" in names
    assert "004_tailored_cvs.py" in names
    assert "006_profile_session_output_language.py" in names
    assert "007_job_additionals.py" in names
    assert "008_interest_listing_index.py" in names
    assert "009_application_journal.py" in names
    assert "010_matching_nullable_score.py" in names
    assert "011_tools_and_technologies.py" in names
    migration_path = Path("alembic/versions/007_job_additionals.py")
    migration_tree = ast.parse(migration_path.read_text(encoding="utf-8"))
    revision_assignment = next(
        node
        for node in migration_tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "revision"
            for target in node.targets
        )
    )
    assert len(ast.literal_eval(revision_assignment.value)) <= 32


def test_migrations_upgrade_and_create_jobs_constraints():
    database_path = Path(tempfile.mktemp(suffix=".db"))
    environment = os.environ.copy()
    environment["DATABASE_URL"] = f"sqlite+pysqlite:///{database_path}"
    try:
        result = _run_alembic(environment, "upgrade", "head")
        assert result.returncode == 0, result.stderr
        with sqlite3.connect(database_path) as connection:
            job_indexes = {row[1] for row in connection.execute("PRAGMA index_list('jobs')")}
            interest_indexes = {row[1] for row in connection.execute("PRAGMA index_list('job_interests')")}
            session_columns = {row[1]: row[4] for row in connection.execute("PRAGMA table_info('profile_sessions')")}
            job_columns = {row[1]: row[4] for row in connection.execute("PRAGMA table_info('jobs')")}
            matching_columns = {row[1]: row[3] for row in connection.execute("PRAGMA table_info('job_matchings')")}
        assert "ix_jobs_created_at" in job_indexes
        assert "ix_jobs_submitter_id" in job_indexes
        assert "ix_job_interests_user_job" in interest_indexes
        assert session_columns["output_language"] == "'English'"
        assert job_columns["additionals"] == "'[]'"
        assert matching_columns["score"] == 0
    finally:
        try:
            database_path.unlink(missing_ok=True)
        except PermissionError:
            pass


def test_processing_outbox_migration_upgrades_and_downgrades(tmp_path):
    database_path = tmp_path / "outbox.db"
    environment = os.environ.copy()
    environment["DATABASE_URL"] = f"sqlite+pysqlite:///{database_path}"

    def run(*args):
        result = _run_alembic(environment, *args)
        assert result.returncode == 0, result.stderr

    def outbox_columns():
        with sqlite3.connect(database_path) as connection:
            return {row[1] for row in connection.execute("PRAGMA table_info('processing_outbox')")}

    run("upgrade", "013_tailoring_documents")
    assert not outbox_columns()
    run("upgrade", "head")
    assert outbox_columns() == {
        "processing_job_id", "task_name", "arguments", "attempts", "last_dispatched_at", "created_at"
    }
    run("downgrade", "013_tailoring_documents")
    assert not outbox_columns()


def test_profile_session_link_migration_preserves_existing_sessions(tmp_path):
    database_path = tmp_path / "profile-link.db"
    environment = os.environ.copy()
    environment["DATABASE_URL"] = f"sqlite+pysqlite:///{database_path}"

    def run(*args):
        result = _run_alembic(environment, *args)
        assert result.returncode == 0, result.stderr

    run("upgrade", "016_job_normalization_v2")
    with sqlite3.connect(database_path) as connection:
        connection.execute("INSERT INTO profile_sessions (id, user_id, status) VALUES ('old', 'user', 'COMPLETED')")
    run("upgrade", "head")
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("SELECT profile_id FROM profile_sessions WHERE id = 'old'").fetchone() == (None,)
        foreign_keys = connection.execute("PRAGMA foreign_key_list('profile_sessions')").fetchall()
        assert any(row[2:5] == ("user_profiles", "profile_id", "id") for row in foreign_keys)
    run("downgrade", "016_job_normalization_v2")
    with sqlite3.connect(database_path) as connection:
        assert "profile_id" not in {row[1] for row in connection.execute("PRAGMA table_info('profile_sessions')")}
        assert connection.execute("SELECT status FROM profile_sessions WHERE id = 'old'").fetchone() == ("COMPLETED",)


def test_cv_style_migration_defaults_existing_requests_to_detailed(tmp_path):
    database_path = tmp_path / "cv-style.db"
    environment = os.environ.copy()
    environment["DATABASE_URL"] = f"sqlite+pysqlite:///{database_path}"

    def run(*args):
        result = _run_alembic(environment, *args)
        assert result.returncode == 0, result.stderr

    def columns():
        with sqlite3.connect(database_path) as connection:
            return {row[1] for row in connection.execute("PRAGMA table_info('cv_requests')")}

    run("upgrade", "017_profile_session_profile")
    with sqlite3.connect(database_path) as connection:
        connection.execute("INSERT INTO users (id, email) VALUES ('cv-style-user', 'cv-style@example.com')")
        connection.execute("INSERT INTO cv_requests (id, user_id) VALUES ('old', 'cv-style-user')")
    run("upgrade", "head")
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("SELECT cv_style FROM cv_requests WHERE id = 'old'").fetchone() == ("detailed",)
    run("downgrade", "017_profile_session_profile")
    assert "cv_style" not in columns()


def test_job_normalization_downgrade_restores_legacy_criteria(tmp_path):
    database_path = tmp_path / "job-downgrade.db"
    environment = os.environ.copy()
    environment["DATABASE_URL"] = f"sqlite+pysqlite:///{database_path}"

    def run(*args):
        result = _run_alembic(environment, *args)
        assert result.returncode == 0, result.stderr

    run("upgrade", "016_job_normalization_v2")
    required = [
        {"text": "BSc", "category": "education", "min_years": None, "hard_constraint": True},
        {"text": "Python", "category": "skill", "min_years": None, "hard_constraint": False},
    ]
    desirable = [{"text": "Cloud", "category": "skill", "min_years": None, "hard_constraint": False}]
    legacy = {"qualifications": ["Legacy"], "skills": ["SQL"]}
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "INSERT INTO jobs (id, title, raw_content, required, desirable) VALUES (?, ?, ?, ?, ?)",
            ("typed", "Typed", "Original posting", json.dumps(required), json.dumps(desirable)),
        )
        connection.execute(
            "INSERT INTO jobs (id, title, required, desirable) VALUES (?, ?, ?, ?)",
            ("legacy", "Legacy", json.dumps(legacy), json.dumps(["Optional"])),
        )
    run("downgrade", "015_keycloak_users")
    with sqlite3.connect(database_path) as connection:
        row = connection.execute("SELECT summary, required, desirable FROM jobs WHERE id='typed'").fetchone()
        old_row = connection.execute("SELECT required, desirable FROM jobs WHERE id='legacy'").fetchone()
    assert row[0] == "Original posting"
    assert json.loads(row[1]) == {"qualifications": ["BSc"], "skills": ["Python"]}
    assert json.loads(row[2]) == {"qualifications": [], "skills": ["Cloud"]}
    assert json.loads(old_row[0]) == legacy
    assert json.loads(old_row[1]) == ["Optional"]


@pytest.mark.skipif(not os.getenv("TEST_POSTGRES_URL"), reason="Set TEST_POSTGRES_URL to a disposable database")
def test_processing_outbox_migration_on_postgres():
    from sqlalchemy import create_engine, text

    postgres_url = os.environ["TEST_POSTGRES_URL"]
    schema = f"test_migrations_{uuid.uuid4().hex}"
    admin = create_engine(postgres_url)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    separator = "&" if "?" in postgres_url else "?"
    environment = os.environ.copy()
    environment["DATABASE_URL"] = f"{postgres_url}{separator}options=-csearch_path%3D{schema}"
    try:
        result = _run_alembic(environment, "upgrade", "head")
        assert result.returncode == 0, result.stderr
        engine = create_engine(environment["DATABASE_URL"])
        try:
            with engine.begin() as connection:
                assert connection.execute(text("SELECT count(*) FROM processing_outbox")).scalar_one() == 0
                connection.execute(
                    text(
                        "INSERT INTO jobs (id, title, raw_content, required, desirable) "
                        "VALUES ('typed', 'Typed', 'Original posting', CAST(:required AS JSON), "
                        "CAST(:desirable AS JSON))"
                    ),
                    {
                        "required": json.dumps([
                            {"text": "Licence", "hard_constraint": True},
                            {"text": "Python", "hard_constraint": False},
                        ]),
                        "desirable": json.dumps([{"text": "Cloud", "hard_constraint": False}]),
                    },
                )
        finally:
            engine.dispose()
        result = _run_alembic(environment, "downgrade", "013_tailoring_documents")
        assert result.returncode == 0, result.stderr
        engine = create_engine(environment["DATABASE_URL"])
        try:
            with engine.connect() as connection:
                row = connection.execute(
                    text("SELECT summary, required, desirable FROM jobs WHERE id='typed'")
                ).one()
                assert row.summary == "Original posting"
                assert row.required == {"qualifications": ["Licence"], "skills": ["Python"]}
                assert row.desirable == {"qualifications": [], "skills": ["Cloud"]}
        finally:
            engine.dispose()
    finally:
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_interest_listing_index_migration_upgrades_and_downgrades():
    migration_tree = ast.parse(Path("alembic/versions/008_interest_listing_index.py").read_text(encoding="utf-8"))
    revision = ast.literal_eval(
        next(
            node.value
            for node in migration_tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "revision" for target in node.targets)
        )
    )
    assert len(revision) <= 32
    database_path = Path(tempfile.mktemp(suffix=".db"))
    environment = os.environ.copy()
    environment["DATABASE_URL"] = f"sqlite+pysqlite:///{database_path}"

    def run(*args):
        result = _run_alembic(environment, *args)
        assert result.returncode == 0, result.stderr

    def interest_indexes():
        with sqlite3.connect(database_path) as connection:
            return {row[1] for row in connection.execute("PRAGMA index_list('job_interests')")}

    try:
        run("upgrade", "head")
        assert "ix_job_interests_user_created" in interest_indexes()
        run("downgrade", "007_job_additionals")
        assert "ix_job_interests_user_created" not in interest_indexes()
        assert "ix_job_interests_user_job" in interest_indexes()
    finally:
        try:
            database_path.unlink(missing_ok=True)
        except PermissionError:
            pass


def test_application_journal_migration_preserves_existing_data_and_reverses():
    database_path = Path(tempfile.mktemp(suffix=".db"))
    environment = os.environ.copy()
    environment["DATABASE_URL"] = f"sqlite+pysqlite:///{database_path}"

    def run(*args):
        result = _run_alembic(environment, *args)
        assert result.returncode == 0, result.stderr

    try:
        run("upgrade", "008_interest_listing_index")
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                "INSERT INTO users (id, email, hashed_password) VALUES (?, ?, ?)",
                ("existing-user", "migration@example.com", "hash"),
            )
            connection.execute(
                "INSERT INTO jobs (id, title, status) VALUES (?, ?, ?)",
                ("existing-job", "Existing job", "completed"),
            )
            connection.execute(
                "INSERT INTO job_interests (id, user_id, job_id) VALUES (?, ?, ?)",
                ("existing-interest", "existing-user", "existing-job"),
            )
            connection.commit()

        run("upgrade", "head")
        with sqlite3.connect(database_path) as connection:
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            application_indexes = {
                row[1] for row in connection.execute("PRAGMA index_list('application_journals')")
            }
            history_indexes = {
                row[1] for row in connection.execute("PRAGMA index_list('application_status_history')")
            }
            unique_indexes = {
                row[1]
                for row in connection.execute("PRAGMA index_list('application_journals')")
                if row[2] == 1
            }
            unique_index_columns = {
                tuple(
                    column[2]
                    for column in connection.execute(f'PRAGMA index_info("{index_name}")')
                )
                for index_name in unique_indexes
            }
            existing_interest = connection.execute(
                "SELECT id FROM job_interests WHERE id = ?", ("existing-interest",)
            ).fetchone()
        assert {"application_journals", "application_status_history"} <= tables
        assert "ix_application_journals_user_created" in application_indexes
        assert "ix_application_status_history_entry_date" in history_indexes
        assert ("user_id", "job_id") in unique_index_columns
        assert existing_interest == ("existing-interest",)
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                "INSERT INTO application_journals (id, user_id, job_id) VALUES (?, ?, ?)",
                ("application-one", "existing-user", "existing-job"),
            )
            connection.commit()
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO application_journals (id, user_id, job_id) VALUES (?, ?, ?)",
                    ("application-two", "existing-user", "existing-job"),
                )

        run("downgrade", "008_interest_listing_index")
        with sqlite3.connect(database_path) as connection:
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            existing_job = connection.execute("SELECT id FROM jobs WHERE id = ?", ("existing-job",)).fetchone()
            existing_interest = connection.execute(
                "SELECT id FROM job_interests WHERE id = ?", ("existing-interest",)
            ).fetchone()
        assert "application_journals" not in tables
        assert "application_status_history" not in tables
        assert existing_job == ("existing-job",)
        assert existing_interest == ("existing-interest",)
    finally:
        try:
            database_path.unlink(missing_ok=True)
        except PermissionError:
            pass


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_application_status_constraint_repair(tmp_path, backend):
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import IntegrityError

    environment = os.environ.copy()
    admin = None
    schema = None
    if backend == "postgres":
        postgres_url = os.getenv("TEST_POSTGRES_URL")
        if not postgres_url:
            pytest.skip("Set TEST_POSTGRES_URL to a disposable database")
        schema = f"test_migrations_{uuid.uuid4().hex}"
        admin = create_engine(postgres_url)
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        separator = "&" if "?" in postgres_url else "?"
        environment["DATABASE_URL"] = f"{postgres_url}{separator}options=-csearch_path%3D{schema}"
    else:
        environment["DATABASE_URL"] = f"sqlite+pysqlite:///{tmp_path / 'statuses.db'}"

    try:
        result = _run_alembic(environment, "upgrade", "018_cv_style")
        assert result.returncode == 0, result.stderr
        engine = create_engine(environment["DATABASE_URL"])
        try:
            with engine.begin() as connection:
                for table in ("application_journals", "application_status_history"):
                    if backend == "sqlite":
                        ddl = connection.execute(
                            text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :name"),
                            {"name": table},
                        ).scalar_one()
                        old_ddl = ddl.replace(", 'Rejected', 'Offered', 'Accepted'", "")
                        assert old_ddl != ddl
                        connection.exec_driver_sql("PRAGMA writable_schema = ON")
                        connection.execute(
                            text("UPDATE sqlite_master SET sql = :sql WHERE type = 'table' AND name = :name"),
                            {"sql": old_ddl, "name": table},
                        )
                        connection.exec_driver_sql("PRAGMA writable_schema = OFF")
                    else:
                        connection.execute(text(f"ALTER TABLE {table} DROP CONSTRAINT applicationstatus"))
                        connection.execute(text(
                            f"ALTER TABLE {table} ADD CONSTRAINT applicationstatus CHECK "
                            "(status IN ('NotStarted', 'Registered', 'Applied', 'Contacted', "
                            "'Screening', 'Interview', 'OnHold', 'Closed'))"
                        ))
            engine.dispose()
            with engine.begin() as connection:
                connection.execute(text("INSERT INTO users (id, email) VALUES ('user', 'status@example.com')"))
                connection.execute(text("INSERT INTO jobs (id, title) VALUES ('job', 'Job')"))
                connection.execute(text(
                    "INSERT INTO application_journals (id, user_id, job_id) VALUES ('app', 'user', 'job')"
                ))
                connection.execute(text(
                    "INSERT INTO application_status_history (id, application_id, status) "
                    "VALUES ('history', 'app', 'NotStarted')"
                ))
            with pytest.raises(IntegrityError), engine.begin() as connection:
                connection.execute(text("UPDATE application_journals SET status = 'Rejected' WHERE id = 'app'"))
        finally:
            engine.dispose()

        result = _run_alembic(environment, "upgrade", "head")
        assert result.returncode == 0, result.stderr
        engine = create_engine(environment["DATABASE_URL"])
        try:
            with engine.begin() as connection:
                for status in ("NotStarted", "Registered", "Applied", "Contacted", "Screening", "Interview",
                               "OnHold", "Closed", "Rejected", "Offered", "Accepted"):
                    for table, row_id in (("application_journals", "app"), ("application_status_history", "history")):
                        connection.execute(
                            text(f"UPDATE {table} SET status = :status WHERE id = :id"),
                            {"status": status, "id": row_id},
                        )
                assert connection.execute(
                    text("SELECT application_id FROM application_status_history WHERE id = 'history'")
                ).scalar_one() == "app"
            for table, row_id in (("application_journals", "app"), ("application_status_history", "history")):
                with pytest.raises(IntegrityError), engine.begin() as connection:
                    connection.execute(
                        text(f"UPDATE {table} SET status = 'Invalid' WHERE id = :id"), {"id": row_id}
                    )
        finally:
            engine.dispose()
        result = _run_alembic(environment, "downgrade", "018_cv_style")
        assert result.returncode == 0, result.stderr
        engine = create_engine(environment["DATABASE_URL"])
        try:
            with engine.begin() as connection:
                for table in ("application_journals", "application_status_history"):
                    assert connection.execute(text(f"SELECT status FROM {table}")).scalar_one() == "Accepted"
                    connection.execute(text(f"UPDATE {table} SET status = 'Rejected'"))
        finally:
            engine.dispose()
    finally:
        if admin is not None:
            with admin.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


def test_matching_score_nullable_migration_preserves_legacy_scores_and_guards_downgrade():
    database_path = Path(tempfile.mktemp(suffix=".db"))
    environment = os.environ.copy()
    environment["DATABASE_URL"] = f"sqlite+pysqlite:///{database_path}"

    def run(*args):
        return _run_alembic(environment, *args)

    try:
        result = run("upgrade", "009_application_journal")
        assert result.returncode == 0, result.stderr
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                "INSERT INTO users (id, email, hashed_password) VALUES (?, ?, ?)",
                ("matching-user", "matching-migration@example.com", "hash"),
            )
            connection.execute(
                "INSERT INTO jobs (id, title, status) VALUES (?, ?, ?)",
                ("matching-job", "Matching job", "completed"),
            )
            connection.execute(
                "INSERT INTO user_profiles (id, user_id, data, output_language) VALUES (?, ?, ?, ?)",
                ("matching-profile", "matching-user", "{}", "English"),
            )
            connection.execute(
                "INSERT INTO job_matchings "
                "(id, user_id, job_id, profile_id, score, eligible, scoring_status, llm_match_output, rules_version) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("legacy-result", "matching-user", "matching-job", "matching-profile", 76, 1, "scored", "{}", "v1"),
            )
            connection.commit()

        result = run("upgrade", "head")
        assert result.returncode == 0, result.stderr
        with sqlite3.connect(database_path) as connection:
            score_column = next(
                row for row in connection.execute("PRAGMA table_info('job_matchings')") if row[1] == "score"
            )
            score = connection.execute(
                "SELECT score FROM job_matchings WHERE id = ?", ("legacy-result",)
            ).fetchone()[0]
            connection.execute("UPDATE job_matchings SET score = NULL WHERE id = ?", ("legacy-result",))
            connection.commit()
        assert score_column[3] == 0
        assert score == 76

        blocked_downgrade = run("downgrade", "009_application_journal")
        assert blocked_downgrade.returncode != 0
        assert "null scores exist" in blocked_downgrade.stderr

        with sqlite3.connect(database_path) as connection:
            connection.execute("UPDATE job_matchings SET score = 76 WHERE id = ?", ("legacy-result",))
            connection.commit()
        result = run("downgrade", "009_application_journal")
        assert result.returncode == 0, result.stderr
        with sqlite3.connect(database_path) as connection:
            score_column = next(
                row for row in connection.execute("PRAGMA table_info('job_matchings')") if row[1] == "score"
            )
            score = connection.execute(
                "SELECT score FROM job_matchings WHERE id = ?", ("legacy-result",)
            ).fetchone()[0]
        assert score_column[3] == 1
        assert score == 76
    finally:
        try:
            database_path.unlink(missing_ok=True)
        except PermissionError:
            pass


def test_tools_and_technologies_migration_preserves_data_and_reverses():
    database_path = Path(tempfile.mktemp(suffix=".db"))
    environment = os.environ.copy()
    environment["DATABASE_URL"] = f"sqlite+pysqlite:///{database_path}"

    def run(*args):
        return _run_alembic(environment, *args)

    try:
        result = run("upgrade", "010_matching_nullable_score")
        assert result.returncode == 0, result.stderr
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                "INSERT INTO jobs (id, title, technical_stack, status) VALUES (?, ?, ?, ?)",
                ("tools-job", "Tools job", '["Python", "FastAPI"]', "completed"),
            )
            connection.commit()

        result = run("upgrade", "head")
        assert result.returncode == 0, result.stderr
        with sqlite3.connect(database_path) as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info('jobs')")}
            value = connection.execute(
                "SELECT tools_and_technologies FROM jobs WHERE id = ?",
                ("tools-job",),
            ).fetchone()[0]
        assert "tools_and_technologies" in columns
        assert "technical_stack" not in columns
        assert value == '["Python", "FastAPI"]'

        result = run("downgrade", "010_matching_nullable_score")
        assert result.returncode == 0, result.stderr
        with sqlite3.connect(database_path) as connection:
            columns = {row[1] for row in connection.execute("PRAGMA table_info('jobs')")}
            value = connection.execute(
                "SELECT technical_stack FROM jobs WHERE id = ?",
                ("tools-job",),
            ).fetchone()[0]
        assert "technical_stack" in columns
        assert "tools_and_technologies" not in columns
        assert value == '["Python", "FastAPI"]'
    finally:
        try:
            database_path.unlink(missing_ok=True)
        except PermissionError:
            pass


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_URL"), reason="Set TEST_POSTGRES_URL to run PostgreSQL boundary coverage"
)
def test_postgres_boundary_uses_fake_provider_and_storage():
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import sessionmaker

    from shared.database import Base
    from shared.models import Job, JobInterest, User

    class FakeJobProvider:
        def extract(self, content):
            return {"title": "Fake role", "content": content}

    class FakeBlobStore:
        def __init__(self):
            self.values = {}

        def upload(self, path, content):
            self.values[path] = content

    provider = FakeJobProvider()
    storage = FakeBlobStore()
    engine = create_engine(os.environ["TEST_POSTGRES_URL"])
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        with engine.connect() as connection:
            assert connection.execute(text("SELECT 1")).scalar_one() == 1
        user = User(email="postgres-boundary@example.com")
        session.add(user)
        session.flush()
        extracted = provider.extract("Python")
        job = Job(url="https://jobs.test/postgres", title=extracted["title"], summary=extracted["content"])
        session.add(job)
        session.flush()
        storage.upload("jobs/fake", extracted)
        session.add(JobInterest(user_id=user.id, job_id=job.id))
        session.commit()
        session.add(JobInterest(user_id=user.id, job_id=job.id))
        with pytest.raises(IntegrityError):
            session.commit()
        assert storage.values["jobs/fake"]["title"] == "Fake role"
    finally:
        session.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_keycloak_users_migration_preserves_users_and_reverses():
    database_path = Path(tempfile.mktemp(suffix=".db"))
    environment = os.environ.copy()
    environment["DATABASE_URL"] = f"sqlite+pysqlite:///{database_path}"

    def run(*args):
        result = _run_alembic(environment, *args)
        assert result.returncode == 0, result.stderr

    def user_columns(connection):
        return {row[1] for row in connection.execute("PRAGMA table_info('users')")}

    try:
        run("upgrade", "014_processing_outbox")
        with sqlite3.connect(database_path) as connection:
            connection.execute(
                "INSERT INTO users (id, email, hashed_password) VALUES (?, ?, ?)",
                ("legacy-user", "legacy@example.com", "hash"),
            )
            connection.commit()

        run("upgrade", "015_keycloak_users")
        with sqlite3.connect(database_path) as connection:
            columns = user_columns(connection)
            assert "hashed_password" not in columns
            assert {
                "keycloak_sub", "email_verified", "username", "first_name", "last_name",
                "is_active", "updated_at", "last_login_at",
            } <= columns
            row = connection.execute(
                "SELECT id, email, keycloak_sub, is_active, email_verified FROM users"
            ).fetchone()
            assert row == ("legacy-user", "legacy@example.com", None, 1, 0)
            indexes = {item[1]: item[2] for item in connection.execute("PRAGMA index_list('users')")}
            assert indexes.get("ix_users_keycloak_sub") == 1

        run("downgrade", "014_processing_outbox")
        with sqlite3.connect(database_path) as connection:
            columns = user_columns(connection)
            assert "hashed_password" in columns
            assert "keycloak_sub" not in columns
            assert connection.execute("SELECT id FROM users").fetchall() == [("legacy-user",)]
    finally:
        try:
            database_path.unlink(missing_ok=True)
        except PermissionError:
            pass
