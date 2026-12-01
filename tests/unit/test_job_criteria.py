from jobs.criteria import criterion_texts, to_matching_groups, typed_criteria
from matching.matching_service import _job_data
from shared.models import Job

TYPED = [
    {"text": "Valid nursing licence", "category": "certification_licence", "min_years": None, "hard_constraint": True},
    {"text": "Wound care", "category": "skill", "min_years": None, "hard_constraint": False},
]


def test_criterion_texts_accepts_every_stored_shape():
    assert criterion_texts(TYPED) == ["Valid nursing licence", "Wound care"]
    assert criterion_texts(["Python"]) == ["Python"]
    assert criterion_texts({"qualifications": ["BSc"], "skills": ["Python"]}) == ["BSc", "Python"]
    assert criterion_texts(None) == []


def test_typed_criteria_gives_legacy_shapes_neutral_defaults():
    assert typed_criteria(TYPED) == TYPED
    assert typed_criteria(["Python"]) == [
        {"text": "Python", "category": "other", "min_years": None, "hard_constraint": False}
    ]
    legacy = typed_criteria({"qualifications": ["BSc"], "skills": ["Python"]})
    assert [(item["text"], item["hard_constraint"]) for item in legacy] == [("BSc", True), ("Python", False)]


def test_hard_constraints_take_the_strict_qualification_path():
    assert to_matching_groups(TYPED) == {"qualifications": ["Valid nursing licence"], "skills": ["Wound care"]}
    assert to_matching_groups(["Python"]) == ["Python"]
    assert to_matching_groups([]) == []


def test_matching_input_uses_typed_criteria():
    job = Job(title="Nurse", required=TYPED, desirable=[], tools_and_technologies=[])

    job_data = _job_data(job)

    assert job_data.required == {"qualifications": ["Valid nursing licence"], "skills": ["Wound care"]}
    assert job_data.desirable == {"qualifications": [], "skills": []}
