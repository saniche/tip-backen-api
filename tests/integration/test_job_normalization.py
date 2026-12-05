import time

import pytest

import jobs.job_normalizer as job_normalizer
from jobs.job_service import NotAJobPostingError
from shared.llm_structured import StructuredProviderError
from shared.models import Job
from tests.keycloak_stub import issue_token


def test_job_normalization_deduplicates_and_exposes_structured_defaults(client):
    token = issue_token(client, "job-int@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    payload = {
        "url": "https://jobs.test/integration",
        "content": "Python Engineer\nBuild APIs with FastAPI",
        "title": "Client Python Engineer",
        "company": "Client Acme",
        "location": "Client Remote",
    }
    first = client.post("/api/v1/jobs/normalize", headers=headers, json=payload)
    second = client.post("/api/v1/jobs/normalize", headers=headers, json=payload)

    assert first.status_code == 202
    for _ in range(20):
        status = client.get(f"/api/v1/processing-jobs/{first.json()['processing_job_id']}", headers=headers)
        if status.json().get("result_id"):
            break
        time.sleep(0.01)
    assert status.json().get("result_id") == first.json()["id"]
    assert second.json()["status"] == "existing"
    job = client.get(f"/api/v1/jobs/{first.json()['id']}", headers=headers).json()
    assert job["title"] == "Client Python Engineer"
    assert job["company"] == "Client Acme"
    assert job["location"] == "Client Remote"
    assert job["salary"] == "$100,000-$120,000 CAD"
    assert job["source"] == "Other"
    assert job["posting_date"] == "2026-10-15"
    assert job["requirements"] == ["Python"]
    assert job["desirables"] == ["FastAPI"]
    assert "Python" in job["tools_and_technologies"]
    assert "technical_stack" not in job
    assert job["additionals"] == ["Health benefits"]


def test_job_normalization_extracts_metadata_when_client_fields_are_absent(client):
    token = issue_token(client, "job-content-only@example.com")["access_token"]
    headers = {"Authorization": "Bearer " + token}
    created = client.post(
        "/api/v1/jobs/normalize",
        headers=headers,
        json={"url": "https://www.indeed.com/viewjob?jk=abc", "content": "Software Engineer posting"},
    )

    assert created.status_code == 202
    job = client.get(f"/api/v1/jobs/{created.json()['id']}", headers=headers).json()
    assert job["title"] == "Normalized Software Engineer"
    assert job["company"] == "Normalized Employer"
    assert job["location"] == "Toronto, Ontario"
    assert job["source"] == "Indeed"
    assert job["requirements"] == ["Python"]


def test_job_normalization_requires_url_and_content(client):
    token = issue_token(client, "job-invalid-request@example.com")["access_token"]
    headers = {"Authorization": "Bearer " + token}

    assert client.post("/api/v1/jobs/normalize", headers=headers, json={"url": "https://jobs.test"}).status_code == 422


def test_job_provider_failure_marks_job_and_processing_failed(client, monkeypatch):
    token = issue_token(client, "job-failure@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    async def fail_normalization(*args, **kwargs):
        raise StructuredProviderError("provider unavailable")

    monkeypatch.setattr(job_normalizer, "normalize_job_content", fail_normalization)
    created = client.post(
        "/api/v1/jobs/normalize", headers=headers,
        json={"url": "https://jobs.test/failure", "content": "Python", "title": "Python Engineer"},
    ).json()
    status = client.get(f"/api/v1/processing-jobs/{created['processing_job_id']}", headers=headers).json()
    job = client.get(f"/api/v1/jobs/{created['id']}", headers=headers).json()

    assert status["status"] == "failed"
    assert job["status"] == "failed"


def test_job_invalid_structured_output_is_not_matchable(client, monkeypatch):
    token = issue_token(client, "job-invalid@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    async def invalid_normalization(*args, **kwargs):
        raise StructuredProviderError("invalid structured output")

    monkeypatch.setattr(job_normalizer, "normalize_job_content", invalid_normalization)
    created = client.post(
        "/api/v1/jobs/normalize", headers=headers,
        json={"url": "https://jobs.test/invalid", "content": "Python", "title": "Python Engineer"},
    ).json()

    assert client.get(f"/api/v1/processing-jobs/{created['processing_job_id']}", headers=headers).json()["status"] == "failed"
    client.post("/api/v1/profile", headers=headers, json={"data": {"skills": ["Python"]}})
    assert client.post("/api/v1/matching", headers=headers, json={"job_ids": [created["id"]]}).status_code == 400


def test_job_detail_exposes_typed_criteria_and_keeps_raw_text_out_of_summary(client):
    token = issue_token(client, "job-typed@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post(
        "/api/v1/jobs/normalize", headers=headers,
        json={"url": "https://jobs.test/typed", "content": "RAW POSTING TEXT\nApply now!"},
    ).json()

    job = client.get(f"/api/v1/jobs/{created['id']}", headers=headers).json()

    assert job["summary"] == "Build APIs for an engineering team."
    assert "RAW POSTING TEXT" not in (job["summary"] or "")
    assert job["requirement_criteria"] == [
        {"text": "Python", "category": "skill", "min_years": None, "hard_constraint": False}
    ]
    assert job["salary_details"]["currency"] == "CAD"
    assert job["posting_language"] == "en"
    assert job["employment_type"] == "full_time"


@pytest.mark.parametrize(
    "desirables",
    [
        {"qualifications": ["PMP"], "skills": ["Python"]},
        [
            {"text": "PMP", "category": "certification_licence", "min_years": None, "hard_constraint": True},
            {"text": "Python", "category": "skill", "min_years": None, "hard_constraint": False},
        ],
    ],
)
def test_job_detail_never_marks_desirables_as_hard_constraints(client, database_session, desirables):
    token = issue_token(client, "legacy-desirables@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    job = Job(
        title="Legacy",
        required={"qualifications": ["Required"], "skills": []},
        desirable=desirables,
    )
    database_session.add(job)
    database_session.commit()
    job_id = job.id
    database_session.close()

    response = client.get(f"/api/v1/jobs/{job_id}", headers=headers)
    assert response.status_code == 200
    result = response.json()
    assert result["requirement_criteria"][0]["hard_constraint"] is True
    assert [item["text"] for item in result["desirable_criteria"]] == ["PMP", "Python"]
    assert all(not item["hard_constraint"] for item in result["desirable_criteria"])


def test_content_that_is_not_a_job_posting_fails_with_the_reason(client, monkeypatch):
    token = issue_token(client, "job-not-posting@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    async def reject(*args, **kwargs):
        raise NotAJobPostingError("Search results page with 25 jobs")

    monkeypatch.setattr(job_normalizer, "normalize_job_content", reject)
    created = client.post(
        "/api/v1/jobs/normalize", headers=headers,
        json={"url": "https://jobs.test/search", "content": "25 jobs found"},
    ).json()

    status = client.get(f"/api/v1/processing-jobs/{created['processing_job_id']}", headers=headers).json()
    job = client.get(f"/api/v1/jobs/{created['id']}", headers=headers).json()

    assert status["status"] == "failed"
    assert status["error"] == "Not a single job posting: Search results page with 25 jobs"
    assert job["status"] == "failed"
