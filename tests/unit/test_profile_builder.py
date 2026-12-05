import pytest

import candidate_profile.profile_builder as profile_builder


@pytest.mark.asyncio
async def test_extract_profile_converts_typed_structured_output(monkeypatch):
    captured = {}

    async def fake_call(*args, **kwargs):
        captured.update({"system": args[0], "content": args[1]})
        schema = args[2]
        return schema(
            Name="Ada",
            Email="",
            Phone="",
            Location="Ottawa",
            LinkedIn="",
            HeadlineTitles=[],
            Tagline="",
            Summary="Engineer",
            SoftSkills=[],
            CoreCompetences=["Leadership"],
            Languages=["French"],
            Certifications=[],
            WorkExperiences=[
                {
                    "Company": "Analytical Engines",
                    "Location": "Ottawa, ON",
                    "Title": "Engineer",
                    "StartDate": "1840",
                    "EndDate": "1843",
                    "Summary": "Built analytical systems",
                    "RealisationDescription": ["Delivered a working engine"],
                }
            ],
            Education=[
                {
                    "Institution": "University",
                    "Location": "Ottawa",
                    "Degree": "MSc",
                    "Field": "Mathematics",
                    "Year": "1840",
                    "Completed": True,
                }
            ],
            TotalYearsOfExperience=5,
            PreferredJobTitles=[],
            PreferredLocations=[],
            Skills=[
                {"Name": "Python", "Level": "Intermediate"},
                {"Name": "Architecture", "Level": "Expert"},
                {"Name": "API design", "Level": "Advanced"},
                {"Name": "Scripting", "Level": "Beginner"},
            ],
            AdditionalInformations=["Available for relocation"],
        )

    monkeypatch.setattr(profile_builder, "call_openai_structured", fake_call)
    profile = await profile_builder.extract_profile(
        {"content": "Ada develops Python systems."},
        output_language="French",
    )

    assert profile.Name == "Ada"
    assert [(skill.Name, skill.Level) for skill in profile.Skills] == [
        ("Architecture", "Expert"),
        ("API design", "Advanced"),
        ("Python", "Intermediate"),
        ("Scripting", "Beginner"),
    ]
    assert profile.TotalYearsOfExperience == 5
    assert profile.WorkExperiences[0].Location == "Ottawa, ON"
    assert profile.CoreCompetences == ["Leadership"]
    assert profile.AdditionalInformations == ["Available for relocation"]
    assert profile.WorkExperiences[0].RealisationDescription == ["Delivered a working engine"]
    assert profile.Education[0].Location == "Ottawa"
    assert profile.Education[0].Completed is True
    assert "in French" in captured["system"]
    assert "only explicitly stated" in captured["system"]
    assert "Omit a skill when the source does not support a level" in captured["system"]


def _output(schema, **overrides):
    values = dict(
        Name="Ada", Email="", Phone="", Location="", LinkedIn="", HeadlineTitles=[], Tagline="",
        Summary="Backend engineer building cloud services.", SoftSkills=[], CoreCompetences=[], Languages=[],
        Certifications=[], WorkExperiences=[], Education=[], TotalYearsOfExperience=0, PreferredJobTitles=[],
        PreferredLocations=[], Skills=[], AdditionalInformations=[],
    )
    values.update(overrides)
    return schema(**values)


async def _extract(monkeypatch, **overrides):
    captured = {}

    async def fake_call(system, user, schema, **kwargs):
        captured["system"] = system
        return _output(schema, **overrides)

    monkeypatch.setattr(profile_builder, "call_openai_structured", fake_call)
    profile = await profile_builder.extract_profile({"content": "resume"}, output_language="English")
    return profile, captured["system"]


@pytest.mark.asyncio
async def test_headline_titles_only_come_first_in_original_order(monkeypatch):
    profile, _ = await _extract(
        monkeypatch,
        HeadlineTitles=["Senior .NET Developer", "Software Engineer"],
        PreferredJobTitles=["Software  engineer", "Cloud Architect"],
    )

    assert profile.PreferredJobTitles == ["Senior .NET Developer", "Software Engineer", "Cloud Architect"]
    assert profile.Tagline == ""


@pytest.mark.asyncio
async def test_tagline_only_is_kept_on_one_line(monkeypatch):
    profile, _ = await _extract(
        monkeypatch, Tagline="Building reliable cloud services\n · C# · .NET · Azure", PreferredJobTitles=["Engineer"]
    )

    assert profile.Tagline == "Building reliable cloud services · C# · .NET · Azure"
    assert profile.PreferredJobTitles == ["Engineer"]


@pytest.mark.asyncio
async def test_titles_and_tagline_are_both_extracted(monkeypatch):
    profile, _ = await _extract(
        monkeypatch, HeadlineTitles=["Senior .NET Developer"], Tagline="Building reliable cloud services"
    )

    assert profile.PreferredJobTitles == ["Senior .NET Developer"]
    assert profile.Tagline == "Building reliable cloud services"
    assert "Building reliable" not in profile.Summary


@pytest.mark.asyncio
async def test_stack_list_tagline_is_kept_as_is(monkeypatch):
    profile, _ = await _extract(monkeypatch, Tagline="C# · .NET · SQL · Azure")

    assert profile.Tagline == "C# · .NET · SQL · Azure"


@pytest.mark.asyncio
async def test_no_headline_and_no_tagline_keeps_preferred_titles(monkeypatch):
    profile, _ = await _extract(monkeypatch, PreferredJobTitles=["Data Engineer", "Analyst"])

    assert profile.PreferredJobTitles == ["Data Engineer", "Analyst"]
    assert profile.Tagline == ""


@pytest.mark.asyncio
async def test_tagline_copied_from_summary_is_dropped(monkeypatch):
    profile, _ = await _extract(monkeypatch, Tagline="Backend engineer building  cloud services.")

    assert profile.Tagline == ""


@pytest.mark.asyncio
async def test_prompt_describes_headline_and_tagline_rules(monkeypatch):
    _, system = await _extract(monkeypatch)

    assert "HeadlineTitles" in system and "Tagline" in system
    assert "Never create the tagline from the summary" in system
    assert "tagline phrase in English" in system
    assert "do not translate technology names" in system
