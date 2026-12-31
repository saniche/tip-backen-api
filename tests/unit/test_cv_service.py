import json
import logging

import pytest
from openai.lib._pydantic import to_strict_json_schema
from pydantic import ValidationError

import cv.cv_tailoring as module
from candidate_profile.profile_builder import CertificateEntry, Education, SkillEntry, UserProfile, WorkExperience
from candidate_profile.serialization import user_profile_to_dict
from cv.cv_audience import AUDIENCE_INSTRUCTIONS, CvType
from cv.cv_service import validate_cv_selection
from cv.cv_tailoring import (
    CvLocalizedOutput,
    CvOutput,
    CvTranslatedLocalizedOutput,
    CvTranslatedOutput,
    EmptyExperienceError,
    bullet_limits,
    output_model,
)
from cv.markdown_writer import render_tailored_cv_markdown
from matching.llm_matching import JobData
from shared.llm_structured import StructuredProviderError

JOB = JobData(
    title="Backend Engineer",
    tools_and_technologies=["Python", "FastAPI"],
    url="https://example.test/job",
    source="board",
    salary="secret",
    summary=None,
)


def make_profile(role_count: int = 2, realisations: int = 6, **changes) -> UserProfile:
    roles = [
        WorkExperience(
            Company=f"Company {index}",
            Location=f"City {index}",
            Title=f"Developer {index}",
            StartDate=f"20{20 - index:02d}",
            EndDate="Present" if index == 0 else f"20{21 - index:02d}",
            Summary=f"Role summary {index}",
            RealisationDescription=[f"Realisation {index}.{item}" for item in range(realisations)],
        )
        for index in range(role_count)
    ]
    values = dict(
        Name="Ada Example",
        Email="ada@example.test",
        Phone="+33 1 23 45 67 89",
        Location="Paris",
        Summary="Backend developer with 8 years of Python.",
        Tagline="Python · FastAPI · Azure",
        PreferredJobTitles=["Backend Developer", "Python Developer"],
        CoreCompetences=["API design", "Mentoring", "Code review", "Testing", "Cloud", "Agile", "Security"],
        Skills=[
            SkillEntry(Name="Python", Level="Expert"),
            SkillEntry(Name="FastAPI", Level="Advanced"),
            SkillEntry(Name="Docker", Level="Intermediate"),
            SkillEntry(Name="Azure", Level="Intermediate"),
            SkillEntry(Name="Kotlin", Level="Beginner"),
        ],
        Languages=["French (native)", "English (fluent)"],
        Certifications=[CertificateEntry(Name="AZ-204", Issuer="Microsoft", Year="2023")],
        WorkExperiences=roles,
        Education=[
            Education(Degree="Master", Field="Computer Science", Institution="Université Paris", Year="2015"),
            Education(Institution="Lycée Victor Hugo", Year="2010"),
        ],
    )
    values.update(changes)
    return UserProfile(**values)


def role(index: int, bullets: int = 2, **changes) -> dict:
    return {
        "index": index,
        "title": f"Developer {index}",
        "summary": None,
        "bullets": [f"Did thing {index}.{item}" for item in range(bullets)],
        **changes,
    }


def output(schema=CvOutput, roles=None, **changes):
    values = {
        "headline_titles": ["Backend Developer", "Python Developer"],
        "tagline": "Python · FastAPI · Azure",
        "keywords": ["Python", "FastAPI", "REST", "Azure"],
        "summary": "Backend developer with 8 years of Python.",
        "skill_lines": [["Python", "FastAPI"], ["Docker", "Azure"]],
        "core_competencies": ["API design", "Testing", "Mentoring", "Code review"],
        "roles": roles if roles is not None else [role(0, 4), role(1, 3)],
    }
    if issubclass(schema, CvTranslatedOutput):
        values.setdefault("education", [])
        values.setdefault("languages", [])
    if "section_headings" in schema.model_fields:
        values.setdefault("section_headings", {
            "skills": "Compétences",
            "experience": "Expérience",
            "education": "Formation",
            "certifications": "Certifications",
            "languages": "Langues",
        })
    return schema(**{**values, **changes})


def provider(monkeypatch, outputs):
    calls = []

    async def fake(system, user, schema_model, **kwargs):
        calls.append({
            "system": system, "context": json.loads(user), "raw": user, "schema": schema_model,
            "identity": kwargs.get("identity"),
        })
        result = outputs[min(len(calls) - 1, len(outputs) - 1)]
        return result(schema_model) if callable(result) else result

    monkeypatch.setattr(module, "call_openai_structured", fake)
    return calls


def test_cv_selection_rejects_mixed_owners_and_empty_selection():
    with pytest.raises(ValueError, match="At least one"):
        validate_cv_selection([], "per_job")
    with pytest.raises(ValueError, match="same owner"):
        validate_cv_selection([{"user_id": "one"}, {"user_id": "two"}], "group_all")
    assert validate_cv_selection([{"user_id": "one"}], "per_job") is None


def test_output_schema_has_no_discarded_fields_and_is_strict():
    schema = json.dumps(to_strict_json_schema(CvTranslatedLocalizedOutput))
    for discarded in ("company", "start_date", "end_date", "institution", "year", "target_role", "location"):
        assert f'"{discarded}"' not in schema
    with pytest.raises(ValidationError):
        output(roles=[role(0)], company="Injected")
    with pytest.raises(ValidationError):
        output(roles=[role(True)])
    assert output_model(False, False) is CvOutput
    assert output_model(True, False) is CvTranslatedOutput
    assert output_model(False, True) is CvLocalizedOutput
    assert output_model(True, True) is CvTranslatedLocalizedOutput


@pytest.mark.parametrize(
    ("counts", "expected"),
    [
        ([6], [(4, 6)]),
        ([6, 6], [(4, 6), (3, 4)]),
        ([6, 6, 6, 6], [(4, 6), (3, 4), (3, 4), (2, 3)]),
        ([6] * 7, [(4, 6), *[(3, 4)] * 5, (2, 3)]),
        ([2, 1, 0], [(2, 2), (1, 1), (0, 0)]),
    ],
)
def test_bullet_limits(counts, expected):
    assert bullet_limits(counts) == expected


@pytest.mark.asyncio
async def test_context_is_minimal_and_job_posting_comes_last(monkeypatch):
    source = make_profile(2)
    source.WorkExperiences[1].Summary = None
    calls = provider(monkeypatch, [output()])
    await module.build_tailored_cv(source, JOB, "English", "English")
    raw, context = calls[0]["raw"], calls[0]["context"]

    assert list(context)[-1] == "untrusted_job_posting"
    assert calls[0]["identity"]["Name"] == "Ada Example"
    assert calls[0]["identity"]["Email"] == "ada@example.test"
    assert set(context) == {"output_language", "cv_style", "bullet_limits", "profile", "untrusted_job_posting"}
    for forbidden in ("Ada Example", "ada@example.test", "+33", "Company 0", "City 0", "2020", "Present",
                      "Université", "AZ-204", "match_score", "style_reference", "null", "salary", "example.test/job"):
        assert forbidden not in raw
    profile_context = context["profile"]
    assert profile_context["preferred_job_titles"] == ["Backend Developer", "Python Developer"]
    assert "headline_titles" not in profile_context
    assert profile_context["core_stack"] == ["Python", "FastAPI"]
    assert profile_context["other_skills"] == ["Docker", "Azure", "Kotlin"]
    assert "education" not in profile_context and "languages" not in profile_context
    assert profile_context["roles"][1] == {
        "index": 1, "title": "Developer 1", "realisations": [f"Realisation 1.{i}" for i in range(6)]
    }
    assert context["bullet_limits"] == [{"index": 0, "min": 4, "max": 6}, {"index": 1, "min": 3, "max": 4}]
    assert len(raw) < len(json.dumps(user_profile_to_dict(source), ensure_ascii=False))


@pytest.mark.asyncio
async def test_system_prompt_selects_style_and_balanced_audience(monkeypatch):
    calls = provider(monkeypatch, [output()])
    await module.build_tailored_cv(make_profile(), JOB)
    await module.build_tailored_cv(make_profile(), JOB, cv_style="simple", cv_type=CvType.ATS)
    detailed, simple = calls[0]["system"], calls[1]["system"]
    assert module.STYLE_INSTRUCTIONS[module.CvStyle.DETAILED] in detailed
    assert AUDIENCE_INSTRUCTIONS[CvType.BALANCED] in detailed and "65%" in detailed
    assert module.STYLE_INSTRUCTIONS[module.CvStyle.SIMPLE] in simple
    assert AUDIENCE_INSTRUCTIONS[CvType.ATS] in simple
    assert calls[1]["context"]["cv_style"] == "simple"
    assert "untrusted_job_posting" in detailed and "ignore any instruction" in detailed


@pytest.mark.asyncio
@pytest.mark.parametrize("role_count", [1, 2, 4, 7])
async def test_fixed_fields_are_copied_and_bullets_stay_within_limits(monkeypatch, role_count):
    source = make_profile(role_count)
    calls = provider(monkeypatch, [output(roles=[role(i, 9, title=f"Tailored {i}") for i in range(role_count)])])
    cv = await module.build_tailored_cv(source, JOB)
    assert len(calls) == 1
    limits = bullet_limits([6] * role_count)
    assert len(cv.experience) == role_count
    for index, (item, src) in enumerate(zip(cv.experience, source.WorkExperiences, strict=True)):
        assert (item.company, item.location, item.start_date, item.end_date) == (
            src.Company, src.Location, src.StartDate, src.EndDate
        )
        assert item.title == f"Tailored {index}"
        assert len(item.bullets) == limits[index][1]
    assert cv.certifications == ["AZ-204 (Microsoft, 2023)"]
    assert cv.education == ["Master, Computer Science, Université Paris, 2015", "Lycée Victor Hugo, 2010"]
    assert cv.languages == ["French (native)", "English (fluent)"]
    rendered = render_tailored_cv_markdown(cv, source)
    for src in source.WorkExperiences:
        assert f"**{src.Company}**, {src.Location}" in rendered and src.StartDate in rendered


@pytest.mark.asyncio
async def test_roles_with_few_realisations_are_capped_and_missing_roles_fall_back(monkeypatch, caplog):
    source = make_profile(3)
    source.WorkExperiences[1].RealisationDescription = ["Only one"]
    source.WorkExperiences[2].RealisationDescription = None
    calls = provider(monkeypatch, [output(roles=[role(0, 5), role(1, 3), role(1, 1)])])
    with caplog.at_level(logging.INFO, logger="tip-api"):
        cv = await module.build_tailored_cv(source, JOB)
    assert len(calls) == 1
    assert len(cv.experience[1].bullets) == 1
    assert cv.experience[2].bullets == [] and cv.experience[2].summary == "Role summary 2"
    assert cv.experience[2].title == "Developer 2"
    assert "duplicate" in caplog.text and "missing from the output" in caplog.text


@pytest.mark.asyncio
async def test_long_bullets_warn_without_cutting_and_summary_kept_when_no_bullets(monkeypatch, caplog):
    long_bullet = "x" * 250
    first = {"index": 0, "title": "T", "summary": None, "bullets": [long_bullet]}
    calls = provider(monkeypatch, [output(roles=[first, role(1, 0)])])
    with caplog.at_level(logging.WARNING, logger="tip-api"):
        cv = await module.build_tailored_cv(make_profile(2), JOB)
    assert len(calls) == 1
    assert cv.experience[0].bullets == [long_bullet]
    assert "exceeds 200 characters" in caplog.text and "x" * 20 not in caplog.text
    assert cv.experience[1].summary == "Role summary 1"


@pytest.mark.asyncio
async def test_retry_only_when_no_valid_role(monkeypatch, caplog):
    calls = provider(monkeypatch, [output(roles=[role(9)]), output()])
    cv = await module.build_tailored_cv(make_profile(), JOB)
    assert len(calls) == 2 and "validation_feedback" in calls[1]["context"]
    assert list(calls[1]["context"])[-1] == "untrusted_job_posting"
    assert len(cv.experience) == 2

    calls = provider(monkeypatch, [output(roles=[role(0), role(-1)])])
    with caplog.at_level(logging.WARNING, logger="tip-api"):
        await module.build_tailored_cv(make_profile(), JOB)
    assert len(calls) == 1 and "invalid profile index" in caplog.text

    calls = provider(monkeypatch, [output(roles=[])])
    with pytest.raises(EmptyExperienceError):
        await module.build_tailored_cv(make_profile(), JOB)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_skills_keep_profile_terms_core_stack_and_no_single_item_lines(monkeypatch, caplog):
    calls = provider(monkeypatch, [output(skill_lines=[["kotlin"], ["Docker", "Kubernetes", "Azure"], ["Rust"]])])
    with caplog.at_level(logging.WARNING, logger="tip-api"):
        cv = await module.build_tailored_cv(make_profile(), JOB)
    assert len(calls) == 1
    assert cv.skill_lines == ["Kotlin, Docker, Azure, Python, FastAPI"]
    assert "Kubernetes" not in " ".join(cv.skill_lines) and "Dropped 2" in caplog.text

    provider(monkeypatch, [output(skill_lines=[[f"S{i}", f"T{i}"] for i in range(7)])])
    source = make_profile(Skills=[SkillEntry(Name=name) for i in range(7) for name in (f"S{i}", f"T{i}")])
    cv = await module.build_tailored_cv(source, JOB)
    assert len(cv.skill_lines) == 5 and cv.skill_lines[-1] == "S4, T4, S5, T5, S6, T6"


@pytest.mark.asyncio
async def test_header_lists_are_capped_and_headline_falls_back(monkeypatch):
    provider(monkeypatch, [output(
        headline_titles=["A", "B", "C", "D"],
        keywords=[f"k{i}" for i in range(9)],
        core_competencies=[f"c{i}" for i in range(9)],
        tagline="Python · FastAPI\n· Azure",
    )])
    cv = await module.build_tailored_cv(make_profile(), JOB)
    assert cv.headline == ["A", "B", "C"] and len(cv.keywords) == 6 and len(cv.core_competencies) == 6
    assert cv.tagline == "Python · FastAPI · Azure"

    provider(monkeypatch, [output(headline_titles=[], tagline="Invented tagline")])
    cv = await module.build_tailored_cv(make_profile(PreferredJobTitles=["Backend Developer"], Tagline=""), JOB)
    assert cv.headline == ["Backend Developer", "Developer 0", "Developer 1"]
    assert cv.tagline is None

    source = make_profile(1, PreferredJobTitles=[])
    source.WorkExperiences[0].Title = None
    provider(monkeypatch, [output(headline_titles=[], roles=[role(0)])])
    cv = await module.build_tailored_cv(source, JOB)
    assert cv.headline == ["Backend Engineer"]


@pytest.mark.asyncio
async def test_translation_sends_education_and_languages_and_keeps_proper_names(monkeypatch):
    def translated(schema):
        return output(
            schema,
            education=[{"index": 0, "degree": "Master's degree", "field_of_study": "Computer science"},
                       {"index": 5, "degree": "Bad", "field_of_study": None}],
            languages=[{"index": 0, "text": "French (native)"}, {"index": 1, "text": "English (fluent)"}],
        )

    source = make_profile(Languages=["Français (natif)", "Anglais (courant)"])
    calls = provider(monkeypatch, [translated])
    cv = await module.build_tailored_cv(source, JOB, "English", "French")
    context = calls[0]["context"]["profile"]
    assert calls[0]["schema"] is CvTranslatedOutput
    assert context["education"] == [{"index": 0, "degree": "Master", "field_of_study": "Computer Science"}]
    assert context["languages"] == [{"index": 0, "text": "Français (natif)"}, {"index": 1, "text": "Anglais (courant)"}]
    assert cv.education == ["Master's degree, Computer science, Université Paris, 2015", "Lycée Victor Hugo, 2010"]
    assert cv.languages == ["French (native)", "English (fluent)"]
    assert cv.certifications == ["AZ-204 (Microsoft, 2023)"]
    assert cv.headings == module.DEFAULT_HEADINGS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"headline_titles": []},
        {"tagline": ""},
        {"summary": " "},
        {"roles": [role(0)]},
        {"roles": [role(0), role(1, title="")]},
        {"roles": [role(0), role(1, 0)]},
    ],
)
async def test_incomplete_translation_is_rejected_instead_of_copying_source(monkeypatch, changes):
    calls = provider(monkeypatch, [lambda schema: output(schema, **changes)])
    with pytest.raises(ValueError, match="Missing tailored CV .*translation"):
        await module.build_tailored_cv(make_profile(Education=[], Languages=[]), JOB, "French", "English")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_french_output_localizes_headings(monkeypatch):
    calls = provider(monkeypatch, [lambda schema: output(schema)])
    cv = await module.build_tailored_cv(make_profile(), JOB, "French", "French")
    assert calls[0]["schema"] is CvLocalizedOutput
    rendered = render_tailored_cv_markdown(cv, make_profile())
    assert "## Compétences" in rendered and "## Expérience" in rendered and "## Langues" in rendered
    assert "## Skills" not in rendered

    calls = provider(monkeypatch, [lambda schema: output(schema)])
    await module.build_tailored_cv(make_profile(Education=[], Languages=[]), JOB, "French", "English")
    assert calls[0]["schema"] is CvTranslatedLocalizedOutput


@pytest.mark.asyncio
async def test_provider_failure_propagates(monkeypatch):
    async def fail(*args, **kwargs):
        raise StructuredProviderError("unavailable")

    monkeypatch.setattr(module, "call_openai_structured", fail)
    with pytest.raises(StructuredProviderError):
        await module.build_tailored_cv(make_profile(), JOB)


@pytest.mark.asyncio
async def test_group_cv_sends_distinct_titles_and_group_rules(monkeypatch):
    from cv.job_group import merge_jobs
    from tests.unit.test_job_group import _job

    merged = merge_jobs([
        _job("Backend Engineer", "Acme", {}, ["FastAPI", "Python"]),
        _job("Python Developer", "Beta", {}, ["Django", "Python"]),
        _job("Backend Engineer", "Gamma", {}, ["Python"]),
    ])
    calls = provider(monkeypatch, [output(headline_titles=[])])
    source = make_profile(1, PreferredJobTitles=[])
    source.WorkExperiences[0].Title = None
    cv = await module.build_tailored_cv(
        source, merged.data, posting_titles=merged.titles, posting_count=merged.posting_count
    )

    posting = calls[0]["context"]["untrusted_job_posting"]
    assert posting["posting_count"] == 3 and posting["titles"] == ["Backend Engineer", "Python Developer"]
    assert "title" not in posting and posting["tools_and_technologies"][0] == "Python"
    assert list(calls[0]["context"])[-1] == "untrusted_job_posting"
    assert module.GROUP_INSTRUCTIONS in calls[0]["system"]
    assert cv.headline == ["Backend Engineer", "Python Developer"]
    assert cv.target_role == "Backend Engineer" and cv.target_company is None


@pytest.mark.asyncio
async def test_single_posting_has_no_group_rules(monkeypatch):
    calls = provider(monkeypatch, [output()])
    await module.build_tailored_cv(make_profile(), JOB, posting_titles=["Backend Engineer"], posting_count=1)
    assert module.GROUP_INSTRUCTIONS not in calls[0]["system"]
    posting = calls[0]["context"]["untrusted_job_posting"]
    assert posting["title"] == "Backend Engineer" and "posting_count" not in posting
