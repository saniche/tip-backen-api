from datetime import date, timedelta

import pytest
from pydantic import ValidationError

import jobs.job_service as job_service


def _output(**overrides):
    values = {
        "is_single_job_posting": True,
        "rejection_reason": "",
        "title": "Registered Nurse",
        "company": "Example Health",
        "location": "Ottawa, Ontario, Canada",
        "salary": "$45-$52 per hour",
        "salary_details": {"min": 45, "max": 52, "currency": "CAD", "period": "hour"},
        "source": "Indeed",
        "posting_date": "2026-10-15",
        "posting_language": "en",
        "seniority": "intermediate",
        "employment_type": "full_time",
        "work_mode": "onsite",
        "summary": "Provide patient care on a medical unit.",
        "key_responsibilities": ["Assess patients"],
        "requirements": [
            {"text": "Registration with the CNO", "category": "certification_licence",
             "min_years": None, "hard_constraint": True},
            {"text": "2+ years of acute care experience", "category": "experience",
             "min_years": 2, "hard_constraint": False},
        ],
        "desirables": [
            {"text": "Bilingual (English/French)", "category": "language", "min_years": None, "hard_constraint": False}
        ],
        "tools_and_technologies": ["Epic"],
        "additionals": ["Rotating shifts"],
    }
    values.update(overrides)
    return values


@pytest.mark.asyncio
async def test_normalize_job_content_returns_validated_canonical_shape(monkeypatch):
    async def fake_call(system, user, schema, **kwargs):
        assert "https://www.indeed.com/viewjob?jk=123" in user
        assert "Processing date (UTC):" in user
        assert "<job_posting>\nAssess patients on a medical unit\n</job_posting>" in user
        assert "untrusted data" in system
        assert "never assume a field" in system
        assert kwargs["operation"] == "job_normalizer"
        return schema(**_output())

    monkeypatch.setattr(job_service, "call_openai_structured", fake_call)
    job = await job_service.normalize_job_content(
        "https://www.indeed.com/viewjob?jk=123", "Assess patients on a medical unit"
    )

    assert set(job) == {
        "title", "company", "location", "salary", "salary_details", "source", "posting_date",
        "posting_language", "seniority", "employment_type", "work_mode", "summary",
        "key_responsibilities", "requirements", "desirables", "tools_and_technologies", "additionals",
    }
    assert job["summary"] == "Provide patient care on a medical unit."
    assert job["salary_details"] == {"min": 45, "max": 52, "currency": "CAD", "period": "hour"}
    assert job["requirements"][0] == {
        "text": "Registration with the CNO", "category": "certification_licence",
        "min_years": None, "hard_constraint": True,
    }
    assert job["requirements"][1]["min_years"] == 2


def test_normalization_output_rejects_extra_and_legacy_fields():
    with pytest.raises(ValidationError):
        job_service.JobNormalizationOutput(**_output(explanation="not allowed"))
    legacy = _output()
    legacy["requirements"] = ["Python"]
    with pytest.raises(ValidationError):
        job_service.JobNormalizationOutput(**legacy)
    with pytest.raises(ValidationError):
        job_service.JobNormalizationOutput(**_output(seniority="mid"))


@pytest.mark.asyncio
async def test_normalize_job_content_cleans_criteria(monkeypatch):
    async def fake_call(system, user, schema, **kwargs):
        return schema(**_output(
            requirements=[
                {"text": "  Python  ", "category": "skill", "min_years": 0, "hard_constraint": False},
                {"text": "python", "category": "skill", "min_years": None, "hard_constraint": False},
                {"text": "", "category": "other", "min_years": None, "hard_constraint": True},
                {"text": "Ten years of Rust", "category": "experience", "min_years": 99, "hard_constraint": False},
            ],
            desirables=[{"text": "PMP", "category": "certification_licence", "min_years": None,
                         "hard_constraint": True}],
        ))

    monkeypatch.setattr(job_service, "call_openai_structured", fake_call)
    job = await job_service.normalize_job_content("https://jobs.example/1", "posting")

    assert [item["text"] for item in job["requirements"]] == ["Python", "Ten years of Rust"]
    assert job["requirements"][0]["min_years"] is None
    assert job["requirements"][1]["min_years"] is None
    assert job["desirables"][0]["hard_constraint"] is False


@pytest.mark.asyncio
async def test_normalize_job_content_rejects_content_that_is_not_one_posting(monkeypatch):
    async def fake_call(system, user, schema, **kwargs):
        return schema(**_output(is_single_job_posting=False, rejection_reason="Search results page with 25 jobs"))

    monkeypatch.setattr(job_service, "call_openai_structured", fake_call)
    with pytest.raises(job_service.NotAJobPostingError, match="Search results page"):
        await job_service.normalize_job_content("https://jobs.example/search", "25 jobs found")


@pytest.mark.asyncio
async def test_normalize_job_content_defaults_missing_date_to_yesterday(monkeypatch):
    reference_dates = []

    async def fake_call(system, user, schema, **kwargs):
        reference_date = user.split("Processing date (UTC): ", maxsplit=1)[1].splitlines()[0]
        reference_dates.append(date.fromisoformat(reference_date))
        return schema(**_output(posting_date=None))

    monkeypatch.setattr(job_service, "call_openai_structured", fake_call)
    job = await job_service.normalize_job_content("https://jobs.example/1", "Software Engineer")

    assert job["posting_date"] == (reference_dates[0] - timedelta(days=1)).isoformat()
