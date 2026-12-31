import json
import os

os.environ["KEYCLOAK_ISSUER"] = "http://keycloak.test/realms/job-process"
os.environ["KEYCLOAK_AUDIENCE"] = "job-process-api"
os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")
os.environ.setdefault("AZURE_STORAGE_CONNECTION_STRING", "UseDevelopmentStorage=true")
os.environ["PII_DETECTOR"] = "code"

import pytest
from fastapi.testclient import TestClient

import auth.security as auth_security
import candidate_profile.profile_builder as profile_builder
import candidate_profile.profile_builder_router as profile_builder_router
import cover_letter.cover_letter_tailoring as cover_letter_tailoring
import cv.cv_tailoring as cv_tailoring
import cv.cv_tailoring_router as cv_tailoring_router
import jobs.job_normalizer as job_normalizer
import jobs.job_service as job_service
import matching.job_matching_router as job_matching_router
import matching.llm_matching as llm_matching
import shared.queue as background_queue
import tailoring.tailoring_router as tailoring_router
from main import app
from shared.database import Base, TestingSessionLocal, get_db, get_testing_db, testing_engine
from shared.models import ProcessingOutbox
from shared.worker import _run_handler
from tests.keycloak_stub import issue_token, jwks


@pytest.fixture(autouse=True)
def database():
    profile_builder_router.SessionLocal = TestingSessionLocal
    cv_tailoring_router.SessionLocal = TestingSessionLocal
    tailoring_router.SessionLocal = TestingSessionLocal
    job_normalizer.SessionLocal = TestingSessionLocal
    job_matching_router.SessionLocal = TestingSessionLocal
    Base.metadata.create_all(testing_engine)
    yield
    Base.metadata.drop_all(testing_engine)


@pytest.fixture(autouse=True)
def keycloak_jwks(monkeypatch):
    """Serve the in-memory test signing key as the realm JWKS instead of calling Keycloak."""
    auth_security.jwks_cache.clear()
    monkeypatch.setattr(auth_security.jwks_cache, "_fetch", lambda: jwks())
    yield
    auth_security.jwks_cache.clear()


@pytest.fixture(autouse=True)
def local_blob_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCAL_BLOB_DIRECTORY", str(tmp_path))


@pytest.fixture(autouse=True)
def eager_background_queue(monkeypatch):
    class EagerQueue:
        async def enqueue_job(self, function, job_id, **kwargs):
            with TestingSessionLocal() as db:
                work = db.get(ProcessingOutbox, job_id)
                name, arguments = work.task_name, dict(work.arguments)
            await _run_handler(name, job_id, arguments, TestingSessionLocal(), False)

        async def aclose(self):
            pass

    async def connect():
        return EagerQueue()

    monkeypatch.setattr(background_queue, "connect_queue", connect)


@pytest.fixture(autouse=True)
def structured_ai_provider(monkeypatch):
    async def fake_call(system, user, schema_model, *, operation, model=None, identity=None):
        if operation == "profile_builder":
            return schema_model(
                Name="Test Candidate", Email="", Phone="", Location="", LinkedIn="", HeadlineTitles=[], Tagline="",
                Summary="Python engineer",
                SoftSkills=[], CoreCompetences=[], Languages=["English"], Certifications=[],
                WorkExperiences=[], Education=[],
                TotalYearsOfExperience=0, PreferredJobTitles=[], PreferredLocations=[],
                Skills=[{"Name": "Python", "Level": "Intermediate"}], AdditionalInformations=[],
            )
        if operation == "job_normalizer":
            return schema_model(
                is_single_job_posting=True,
                rejection_reason="",
                title="Normalized Software Engineer",
                company="Normalized Employer",
                location="Toronto, Ontario",
                salary="$100,000-$120,000 CAD",
                salary_details={"min": 100000, "max": 120000, "currency": "CAD", "period": "year"},
                source="Indeed" if "indeed." in user.lower() else "Other",
                posting_date="2026-10-15",
                posting_language="en",
                seniority="unspecified",
                employment_type="full_time",
                work_mode="unspecified",
                summary="Build APIs for an engineering team.",
                key_responsibilities=["Build APIs"],
                requirements=[{"text": "Python", "category": "skill", "min_years": None, "hard_constraint": False}],
                desirables=[{"text": "FastAPI", "category": "skill", "min_years": None, "hard_constraint": False}],
                tools_and_technologies=["Python", "FastAPI"],
                additionals=["Health benefits"],
            )
        if operation == "job_matching":
            context = json.loads(user)
            job = context["job"]
            profile_text = str(context["profile"]).lower()

            def criteria(values):
                if isinstance(values, list):
                    return values
                return [
                    *values.get("qualifications", []),
                    *values.get("skills", []),
                ]

            def assessments(values):
                return [
                    {
                        "judgment": "Yes" if str(value).lower() in profile_text else "No",
                        "criterion": str(value),
                        "evidence": (
                            f"The profile includes {value}."
                            if str(value).lower() in profile_text
                            else f"The profile does not establish {value}."
                        ),
                    }
                    for value in values
                ]

            return schema_model(
                requirements=assessments(criteria(job.get("required") or {})),
                desirables=assessments(criteria(job.get("desirable") or {})),
                notes="Profile compared with the supplied criteria.",
                analysis={
                    "eligibility": "Eligibility depends on evidence for mandatory criteria.",
                    "matching": "The profile has been compared with the listed criteria.",
                    "chance_of_success": "Hiring prospects remain uncertain.",
                },
            )
        if operation == "cv_tailoring":
            context = json.loads(user)
            roles = context["profile"].get("roles", [])
            values = {
                "headline_titles": ["Python Engineer"],
                "tagline": context["profile"].get("tagline"),
                "keywords": ["Python"],
                "summary": "Python Engineer",
                "skill_lines": [["Python"]],
                "core_competencies": [],
                "roles": [
                    {"index": role["index"], "title": role.get("title") or "Engineer", "summary": None, "bullets": []}
                    for role in roles
                ],
            }
            if "education" in schema_model.model_fields:
                values.update(education=[], languages=[])
            if "section_headings" in schema_model.model_fields:
                values["section_headings"] = {
                    "skills": "Skills", "experience": "Experience", "education": "Education",
                    "certifications": "Certifications", "languages": "Languages",
                }
            return schema_model(**values)
        if operation == "cover_letter_tailoring":
            return schema_model(
                greeting="Dear Hiring Manager,",
                paragraphs=["I am a Python engineer ready to contribute to your team."],
                closing="Sincerely,",
            )
        raise AssertionError(f"Unexpected operation: {operation}")

    monkeypatch.setattr(profile_builder, "call_openai_structured", fake_call)
    monkeypatch.setattr(job_service, "call_openai_structured", fake_call)
    monkeypatch.setattr(llm_matching, "call_openai_structured", fake_call)
    monkeypatch.setattr(cv_tailoring, "call_openai_structured", fake_call)
    monkeypatch.setattr(cover_letter_tailoring, "call_openai_structured", fake_call)


@pytest.fixture
def database_session(database):
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client():
    app.dependency_overrides[get_db] = get_testing_db
    return TestClient(app)


@pytest.fixture
def user(client):
    return issue_token(client, "user@example.com")
