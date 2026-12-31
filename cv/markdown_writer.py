import re
import unicodedata

from cv.cv_tailoring import DEFAULT_HEADINGS, TailoredExperience


def slugify(text: str, fallback: str = "document", max_length: int = 60) -> str:
    """ASCII, filesystem/blob-safe slug (no slashes or spaces)."""
    normalized = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")[:max_length].strip("-")
    return slug or fallback


MAX_FILENAME_PART = 40


def pascal_case(text: str | None, max_length: int = MAX_FILENAME_PART) -> str:
    """ASCII PascalCase, blob-safe: "Acme Corp." -> "AcmeCorp", "Développeur .NET" -> "DeveloppeurNET"."""
    normalized = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    words = re.findall(r"[A-Za-z0-9]+", normalized)
    return "".join(word[0].upper() + word[1:] for word in words)[:max_length]


def document_filename(profile, company: str | None, role: str | None, kind: str) -> str:
    """<FullName>_<Company>_<Role>_<kind>.md, each part in PascalCase; empty parts are left out.

    kind is "cv" or "letter". Example: JaneDoe_AcmeCorp_PythonEngineer_cv.md
    """
    name = getattr(profile, "Name", "") if profile is not None else ""
    parts = [part for part in (pascal_case(name), pascal_case(company), pascal_case(role)) if part]
    return "_".join([*parts, kind]) + ".md"


def contact_lines(profile) -> list[str]:
    """Deterministic header copied from the profile, one field per line (never LLM-written)."""
    if profile is None:
        return []
    lines: list[str] = []
    location = (getattr(profile, "Location", "") or "").strip()
    phone = (getattr(profile, "Phone", "") or "").strip()
    email = (getattr(profile, "Email", "") or "").strip()
    linkedin = (getattr(profile, "LinkedIn", "") or "").strip()
    if location:
        lines.append(location)
    if phone:
        digits = re.sub(r"[^\d+]", "", phone)
        lines.append(f"[{phone}](tel:{digits})" if digits else phone)
    if email:
        lines.append(f"<{email}>")
    if linkedin:
        url = linkedin if linkedin.startswith(("http://", "https://")) else f"https://{linkedin}"
        lines.append(f"[{linkedin}]({url})")
    return [f"{line}  " for line in lines]  # trailing double space = hard line break in markdown


def _section(title: str, items: list[str], *, bullets: bool = True) -> list[str]:
    items = [item.strip() for item in items or [] if item and item.strip()]
    if not items:
        return []
    body = [f"- {item}" for item in items] if bullets else [", ".join(items)]
    return ["", f"## {title}", *body]


def _experience_section(title: str, experiences: list[TailoredExperience]) -> list[str]:
    content = []
    for experience in experiences or []:
        block = []
        company = (experience.company or "").strip()
        location = (experience.location or "").strip()
        if company:
            block.append(f"**{company}**" + (f", {location}" if location else ""))
        elif location:
            block.append(location)

        role_title = (experience.title or "").strip()
        dates = " – ".join(
            value.strip() for value in (experience.start_date, experience.end_date) if value and value.strip()
        )
        role = ", ".join(value for value in (role_title, dates) if value)
        if role:
            block.append(f"**{role}**")

        summary = (experience.summary or "").strip()
        if summary:
            block.append(summary)
        block.extend(f"- {bullet.strip()}" for bullet in experience.bullets if bullet.strip())

        if block:
            if content:
                content.append("")
            content.extend(block)

    return ["", f"## {title}", *content] if content else []


def _hard_breaks(lines: list[str]) -> list[str]:
    """Trailing double space = markdown line break, so the lines stay one block."""
    return [*(f"{line}  " for line in lines[:-1]), *lines[-1:]]


def _skills_section(title: str, skill_lines: list[str]) -> list[str]:
    lines = [line.strip() for line in skill_lines or [] if line and line.strip()]
    return ["", f"## {title}", *_hard_breaks(lines)] if lines else []


def _competency_columns(competencies: list[str]) -> list[str]:
    """Two competencies per line, read left to right, with no heading and no table (ATS-safe).
    The left item is padded so the columns line up in plain text."""
    items = [item.strip() for item in competencies or [] if item and item.strip()]
    if not items:
        return []
    width = max(len(item) for item in items[::2])
    rows = [
        f"▪ {items[index]:<{width}}    ▪ {items[index + 1]}" if index + 1 < len(items) else f"▪ {items[index]}"
        for index in range(0, len(items), 2)
    ]
    return ["", *_hard_breaks(rows)]


def render_tailored_cv_markdown(cv, profile=None) -> str:
    """Order: name, contacts, headline, tagline, keyword line, summary, core competencies (two per
    line, no heading), skills, experience, education, certifications, languages."""
    headings = {**DEFAULT_HEADINGS, **(getattr(cv, "headings", None) or {})}
    name = (getattr(profile, "Name", "") or "").strip() if profile is not None else ""
    lines = [f"# {name or 'Tailored CV'}", *contact_lines(profile)]
    headline = " | ".join(title.strip() for title in getattr(cv, "headline", []) or [] if title and title.strip())
    if headline:
        lines.extend(["", f"## {headline}"])
    intro = []
    tagline = (getattr(cv, "tagline", "") or "").strip()
    if tagline:
        intro.append(f"**{tagline}**")
    keywords = " · ".join(item.strip() for item in getattr(cv, "keywords", []) or [] if item and item.strip())
    if keywords:
        intro.append(keywords)
    if intro:
        lines.extend(["", *(f"{line}  " for line in intro[:-1]), intro[-1]])
    summary = (getattr(cv, "summary", "") or "").strip()
    if summary:
        lines.extend(["", summary])
    skills = _skills_section(headings["skills"], getattr(cv, "skill_lines", []))
    competencies = _competency_columns(getattr(cv, "core_competencies", []))
    if competencies and not skills:
        skills = ["", f"## {headings['skills']}"]
    lines.extend(skills)
    lines.extend(competencies)
    lines.extend(_experience_section(headings["experience"], getattr(cv, "experience", [])))
    lines.extend(_section(headings["education"], getattr(cv, "education", [])))
    lines.extend(_section(headings["certifications"], getattr(cv, "certifications", [])))
    lines.extend(_section(headings["languages"], getattr(cv, "languages", [])))
    return "\n".join(lines) + "\n"


def suggest_filename(cv, profile=None) -> str:
    return document_filename(profile, getattr(cv, "target_company", None), getattr(cv, "target_role", None), "cv")
