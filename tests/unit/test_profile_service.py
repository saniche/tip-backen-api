from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy.orm import Session

from candidate_profile.profile_service import (
    apply_profile_edits,
    begin_profile_write,
    consolidate_profile_fragments,
    get_owned_profile,
    merge_profile_values,
)
from shared.database import Base, create_database_engine
from shared.models import UserProfile


def test_consolidate_profile_fragments_uses_user_precedence_over_inferred_values():
    fragments = [
        {
            "data": {
                "name": "Alice Example",
                "summary": "Senior software engineer with Python experience.",
                "skills": ["Python", "SQL"],
                "languages": ["English"],
            },
            "evidence_type": "extracted",
        },
        {
            "data": {
                "summary": "This was inferred and should be replaced.",
                "skills": ["Python", "FastAPI"],
            },
            "evidence_type": "inferred",
        },
        {
            "data": {
                "summary": "Lead software engineer.",
                "skills": ["Python", "PostgreSQL"],
                "languages": ["English", "Spanish"],
            },
            "evidence_type": "user_edited",
        },
    ]

    result = consolidate_profile_fragments(fragments)

    assert result["name"] == "Alice Example"
    assert result["summary"] == "Lead software engineer."
    assert result["skills"] == ["Python", "PostgreSQL"]
    assert result["languages"] == ["English", "Spanish"]


def test_session_fragments_merge_populated_values_and_deduplicate_lists():
    result = consolidate_profile_fragments([
        {"data": {
            "name": "", "total_years_of_experience": 0, "languages": ["English", " english "],
            "skills": [{"Name": "Driving", "Level": "Beginner"}],
            "education": [{"Institution": "College", "Completed": False}],
        }},
        {"data": {
            "name": "Driver", "total_years_of_experience": 5, "languages": ["ENGLISH", "French"],
            "skills": [{"Name": "Driving", "Level": "Beginner"}, {"Name": "Logistics", "Level": "Expert"}],
            "education": [
                {"Institution": "college", "Completed": False},
                {"Institution": "College", "Completed": True},
            ],
        }},
        {"data": {"name": "Another Name", "total_years_of_experience": 8}},
    ])

    assert result["name"] == "Driver"
    assert result["total_years_of_experience"] == 5
    assert result["languages"] == ["English", "French"]
    assert result["skills"] == [
        {"Name": "Logistics", "Level": "Expert"}, {"Name": "Driving", "Level": "Beginner"}
    ]
    assert result["education"] == [
        {"Institution": "College", "Completed": False}, {"Institution": "College", "Completed": True}
    ]


def test_session_merge_keeps_user_edited_empty_and_list_values():
    data, evidence = merge_profile_values(
        {"name": "", "languages": ["Spanish"]},
        {"name": "user_edited", "languages": "user_edited"},
        [{"data": {"name": "Extracted", "languages": ["French"]}, "evidence_type": "extracted"}],
    )
    assert data == {"name": "", "languages": ["Spanish"]}
    assert evidence == {"name": "user_edited", "languages": "user_edited"}


@pytest.mark.parametrize("in_memory", [False, True])
def test_profile_write_lock_preserves_overlapping_edit_and_build(tmp_path, in_memory):
    url = "sqlite+pysqlite:///:memory:" if in_memory else f"sqlite+pysqlite:///{tmp_path / 'profiles.db'}"
    engine = create_database_engine(url)
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        profile = UserProfile(user_id="user", data={"name": "Old"}, evidence={})
        db.add(profile)
        db.commit()
        profile_id = profile.id

    locked, editor_started, editor_locked, release = Event(), Event(), Event(), Event()

    def build():
        with Session(engine) as db:
            begin_profile_write(db)
            profile = get_owned_profile(db, "user", profile_id, for_update=True)
            assert profile is not None
            locked.set()
            assert release.wait(5)
            profile.data = {"name": "Extracted", "summary": "New summary"}
            profile.evidence = {"name": "extracted", "summary": "extracted"}
            db.commit()

    def edit():
        assert locked.wait(5)
        with Session(engine) as db:
            editor_started.set()
            begin_profile_write(db)
            editor_locked.set()
            profile = get_owned_profile(db, "user", profile_id, for_update=True)
            assert profile is not None
            apply_profile_edits(profile, {"name": "Edited"}, None, None)
            db.commit()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            build_future = pool.submit(build)
            edit_future = pool.submit(edit)
            assert editor_started.wait(5)
            assert not editor_locked.wait(0.2)
            release.set()
            build_future.result(timeout=10)
            edit_future.result(timeout=10)
        with Session(engine) as db:
            profile = db.get(UserProfile, profile_id)
            assert profile.data == {"name": "Edited", "summary": "New summary"}
            assert profile.evidence == {"name": "user_edited", "summary": "extracted"}
    finally:
        engine.dispose()
