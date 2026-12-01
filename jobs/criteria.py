"""Typed job criteria shared by normalization, matching and tailoring.

Normalization stores `Job.required` / `Job.desirable` as a list of criterion dicts
(see `jobs.job_service.CriterionOutput`). Older rows hold either a flat list of strings or a
`{"qualifications": [...], "skills": [...]}` dict; every helper here accepts all three shapes so
existing data keeps working without a backfill.
"""

from typing import Any

CRITERION_CATEGORIES = (
    "education",
    "certification_licence",
    "experience",
    "skill",
    "language",
    "work_authorization",
    "clearance",
    "availability",
    "other",
)
MAX_MIN_YEARS = 40


def is_typed_criteria(value: Any) -> bool:
    """True for the current storage shape: a list of criterion dicts."""
    return isinstance(value, list) and bool(value) and all(isinstance(item, dict) for item in value)


def criterion_texts(value: Any) -> list[str]:
    """Flat list of criterion texts for any stored shape (used by API responses)."""
    if value is None:
        return []
    if isinstance(value, dict):
        return [str(item) for key in ("qualifications", "skills") for item in (value.get(key) or [])]
    if isinstance(value, list):
        return [str(item["text"]) if isinstance(item, dict) else str(item) for item in value]
    return []


def typed_criteria(value: Any) -> list[dict]:
    """Typed criteria for any stored shape; legacy items get neutral defaults."""
    if is_typed_criteria(value):
        return [dict(item) for item in value]
    if isinstance(value, dict):
        return [
            *({"text": text, "category": "other", "min_years": None, "hard_constraint": True}
              for text in criterion_texts({"qualifications": value.get("qualifications")})),
            *({"text": text, "category": "skill", "min_years": None, "hard_constraint": False}
              for text in criterion_texts({"skills": value.get("skills")})),
        ]
    return [
        {"text": text, "category": "other", "min_years": None, "hard_constraint": False}
        for text in criterion_texts(value)
    ]


def to_matching_groups(value: Any) -> dict[str, list[str]] | list | None:
    """Shape expected by the current matching contract.

    Hard constraints become `qualifications` (strict: every one must be met for eligibility);
    everything else becomes `skills` (flexible threshold). Legacy shapes pass through unchanged.
    """
    if not is_typed_criteria(value):
        return value
    return {
        "qualifications": [item["text"] for item in value if item.get("hard_constraint")],
        "skills": [item["text"] for item in value if not item.get("hard_constraint")],
    }


def clean_criteria(items: list[dict], *, allow_hard_constraints: bool) -> list[dict]:
    """Drop empty and duplicate criteria, clamp implausible year counts.

    Desirables can never be hard constraints: a preferred item cannot make a candidate ineligible.
    """
    cleaned: list[dict] = []
    seen: set[str] = set()
    for item in items:
        text = " ".join(str(item.get("text") or "").split())
        key = text.casefold()
        if not text or key in seen:
            continue
        seen.add(key)
        category = item.get("category") if item.get("category") in CRITERION_CATEGORIES else "other"
        min_years = item.get("min_years")
        if not isinstance(min_years, int) or isinstance(min_years, bool) or not 0 < min_years <= MAX_MIN_YEARS:
            min_years = None
        cleaned.append(
            {
                "text": text,
                "category": category,
                "min_years": min_years,
                "hard_constraint": bool(item.get("hard_constraint")) and allow_hard_constraints,
            }
        )
    return cleaned
