from datetime import date

from candidate_profile.profile_builder import UserProfile
from cover_letter.cover_letter_tailoring import TailoredCoverLetter
from cover_letter.cover_letter_writer import render_cover_letter_markdown, suggest_cover_letter_filename
from cv.cv_tailoring import TailoredCv, TailoredExperience
from cv.markdown_writer import pascal_case, render_tailored_cv_markdown, suggest_filename

PROFILE = UserProfile(
    Name="Jane Doe",
    Location="Ottawa, ON",
    Phone="+1 (613) 555-0100",
    Email="jane@example.com",
    LinkedIn="linkedin.com/in/jane",
)


def test_cv_has_deterministic_header_and_omits_empty_sections():
    cv = TailoredCv(
        target_role="Python Engineer",
        headline=["Python Engineer", "Backend Developer"],
        summary="Builds APIs.",
        experience=[TailoredExperience(title="Engineer", bullets=["Built APIs"])],
        skill_lines=["Python, SQL"],
    )

    markdown = render_tailored_cv_markdown(cv, PROFILE)

    lines = markdown.splitlines()
    assert lines[0] == "# Jane Doe"
    assert "Ottawa, ON" in markdown
    assert "[+1 (613) 555-0100](tel:+16135550100)" in markdown
    assert "<jane@example.com>" in markdown
    assert "[linkedin.com/in/jane](https://linkedin.com/in/jane)" in markdown
    assert "## Python Engineer | Backend Developer" in markdown
    assert "## Experience\n**Engineer**\n- Built APIs" in markdown
    assert "## Skills\nPython, SQL" in markdown
    for heading in ("Education", "Certifications", "Languages"):
        assert f"## {heading}" not in markdown


def test_cv_renders_sections_in_rule_order():
    cv = TailoredCv(
        headline=["Backend Developer"],
        tagline="Python · FastAPI",
        keywords=["Python", "FastAPI", "REST", "Azure"],
        summary="Builds APIs.",
        skill_lines=["Python, FastAPI", "Docker, Azure"],
        core_competencies=["API design", "Testing"],
        experience=[TailoredExperience(company="Acme", title="Developer", bullets=["Built APIs"])],
        education=["Master, Computer Science, Université, 2015"],
        certifications=["AZ-204 (Microsoft, 2023)"],
        languages=["French (native)"],
    )

    markdown = render_tailored_cv_markdown(cv, PROFILE)

    order = [
        "# Jane Doe", "<jane@example.com>", "## Backend Developer", "**Python · FastAPI**",
        "Python · FastAPI · REST · Azure", "Builds APIs.", "## Skills",
        "Python, FastAPI  \nDocker, Azure\n", "▪ API design    ▪ Testing",
        "## Experience", "## Education", "## Certifications", "## Languages",
    ]
    positions = [markdown.index(item) for item in order]
    assert positions == sorted(positions)


def test_core_competencies_render_two_per_line_without_heading():
    cv = TailoredCv(
        summary="Builds APIs.",
        core_competencies=["API design", "Testing", "Mentoring and coaching", "Code review", "Cloud"],
    )

    markdown = render_tailored_cv_markdown(cv)

    assert (
        "Builds APIs.\n\n## Skills\n\n"
        "▪ API design                ▪ Testing  \n"
        "▪ Mentoring and coaching    ▪ Code review  \n"
        "▪ Cloud\n"
    ) in markdown
    assert markdown.count("## ") == 1 and "|" not in markdown
    assert render_tailored_cv_markdown(TailoredCv(summary="S")) == "# Tailored CV\n\nS\n"


def test_cv_without_profile_keeps_a_neutral_title_and_uses_localized_headings():
    cv = TailoredCv(summary="S", skill_lines=["A, B"], headings={"skills": "Compétences"})
    markdown = render_tailored_cv_markdown(cv)
    assert markdown.startswith("# Tailored CV")
    assert "## Compétences" in markdown


def test_cv_experience_uses_two_line_company_and_role_header():
    cv = TailoredCv(
        target_role="Engineer",
        experience=[
            TailoredExperience(
                company="Analytical Engines",
                location="Ottawa, ON",
                title="Software Engineer",
                start_date="2020",
                end_date="2023",
                summary="Built engines.",
                bullets=["Delivered a working engine."],
            )
        ],
    )

    markdown = render_tailored_cv_markdown(cv, UserProfile(Name="Ada Example"))

    assert (
        "## Experience\n"
        "**Analytical Engines**, Ottawa, ON\n"
        "**Software Engineer, 2020 – 2023**\n"
        "Built engines.\n"
        "- Delivered a working engine."
    ) in markdown


def test_filenames_use_pascal_name_company_and_role():
    cv = TailoredCv(target_role="Python Engineer", target_company="Acme Corp.")

    assert suggest_filename(cv, PROFILE) == "JaneDoe_AcmeCorp_PythonEngineer_cv.md"
    assert suggest_filename(TailoredCv(target_role="Python Engineer"), PROFILE) == "JaneDoe_PythonEngineer_cv.md"
    assert suggest_filename(TailoredCv()) == "cv.md"


def test_filename_parts_are_ascii_blob_safe_and_capped():
    profile = UserProfile(Name="Éloïse d'Arc-Dupont")
    cv = TailoredCv(target_role="Développeur .NET / C# senior", target_company="Société Générale")

    assert suggest_filename(cv, profile) == "EloiseDArcDupont_SocieteGenerale_DeveloppeurNETCSenior_cv.md"
    assert pascal_case("x " * 50) == "X" * 40
    assert pascal_case("AWS iOS engineer") == "AWSIOSEngineer"


def test_cover_letter_layout_uses_code_for_facts_and_llm_text_for_prose():
    letter = TailoredCoverLetter(
        greeting="Dear Hiring Manager,", paragraphs=["First.", "Second."], closing="Sincerely,"
    )

    markdown = render_cover_letter_markdown(letter, PROFILE, "Python Engineer", "Acme", today=date(2026, 10, 27))

    assert markdown.startswith("# Jane Doe")
    assert "2026-10-27" in markdown
    assert "Hiring Team, Acme" in markdown and "**Re: Python Engineer**" in markdown
    assert markdown.index("Dear Hiring Manager,") < markdown.index("First.") < markdown.index("Second.")
    assert markdown.rstrip().splitlines()[-2:] == ["Sincerely,", "Jane Doe"]
    assert suggest_cover_letter_filename(PROFILE, "Python Engineer", "Acme") == "JaneDoe_Acme_PythonEngineer_letter.md"
    assert suggest_cover_letter_filename(PROFILE, "Python Engineer", None) == "JaneDoe_PythonEngineer_letter.md"
    assert "Hiring Team\n" in render_cover_letter_markdown(letter, PROFILE, "", None)
