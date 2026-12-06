import asyncio
import time
from io import BytesIO

import pytest
from docx import Document
from sqlalchemy import select

import candidate_profile.profile_builder_router as profile_builder_router
from candidate_profile.profile_builder import CertificateEntry, Education, SkillEntry, UserProfile, WorkExperience
from shared.database import TestingSessionLocal
from shared.llm_structured import StructuredProviderError
from shared.models import ProcessingJob, ProcessingOutbox, ProfileFragment, ProfileSession
from shared.worker import _fail_exhausted
from tests.keycloak_stub import issue_token


def test_profile_processing_accepts_markdown(client, monkeypatch):
    token = issue_token(client, "profile-markdown@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session = client.post("/api/v1/profile/sessions", headers=headers).json()
    received = {}

    async def capture_profile(document, output_language="English"):
        received.update(document)
        received["output_language"] = output_language
        return UserProfile(Name="Markdown Candidate")

    monkeypatch.setattr(profile_builder_router, "extract_profile", capture_profile)
    upload = client.post(
        f"/api/v1/profile/sessions/{session['id']}/files",
        headers=headers,
        files={"file": ("resume.md", b"# Markdown Candidate\nPython engineer", "text/markdown")},
    )

    assert upload.status_code == 202
    assert received["content"] == "# Markdown Candidate\nPython engineer"
    assert received["name"] == "resume.md"
    assert received["output_language"] == "English"


def test_profile_processing_extracts_docx_text(client, monkeypatch):
    token = issue_token(client, "profile-docx@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session = client.post("/api/v1/profile/sessions", headers=headers).json()
    document = Document()
    document.add_paragraph("DOCX Candidate")
    document.add_table(rows=1, cols=1).cell(0, 0).text = "Python engineer"
    content = BytesIO()
    document.save(content)
    received = {}

    async def capture_profile(document, output_language="English"):
        received.update(document)
        received["output_language"] = output_language
        return UserProfile(Name="DOCX Candidate")

    monkeypatch.setattr(profile_builder_router, "extract_profile", capture_profile)
    upload = client.post(
        f"/api/v1/profile/sessions/{session['id']}/files",
        headers=headers,
        files={
            "file": (
                "resume.docx",
                content.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )

    assert upload.status_code == 202
    assert "DOCX Candidate" in received["content"]
    assert "Python engineer" in received["content"]
    assert received["name"] == "resume.docx"
    assert received["output_language"] == "English"


def test_profile_session_language_applies_to_all_extraction(client, monkeypatch):
    token = issue_token(client, "profile-language@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session_response = client.post(
        "/api/v1/profile/sessions",
        headers=headers,
        json={"output_language": "French"},
    )
    session = session_response.json()
    received_languages = []

    async def capture_profile(document, output_language="English"):
        received_languages.append(output_language)
        return UserProfile(Name="Candidat")

    monkeypatch.setattr(profile_builder_router, "extract_profile", capture_profile)
    for filename in ("resume.txt", "experience.txt"):
        upload = client.post(
            f"/api/v1/profile/sessions/{session['id']}/files",
            headers=headers,
            files={"file": (filename, b"Python engineer", "text/plain")},
        )
        assert upload.status_code == 202

    profile = client.get("/api/v1/profile", headers=headers).json()
    session_detail = client.get(f"/api/v1/profile/sessions/{session['id']}", headers=headers).json()
    assert session_response.json()["output_language"] == "French"
    assert session_detail["output_language"] == "French"
    assert received_languages
    assert set(received_languages) == {"French"}
    assert profile["output_language"] == "French"


def test_profile_upload_rejects_unsupported_content_type(client):
    token = issue_token(client, "profile-unsupported@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session = client.post("/api/v1/profile/sessions", headers=headers).json()

    response = client.post(
        f"/api/v1/profile/sessions/{session['id']}/files",
        headers=headers,
        files={"file": ("resume.bin", b"not supported", "application/octet-stream")},
    )

    assert response.status_code == 422


def test_profile_upload_rejects_invalid_docx(client):
    token = issue_token(client, "profile-invalid-docx@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session = client.post("/api/v1/profile/sessions", headers=headers).json()

    response = client.post(
        f"/api/v1/profile/sessions/{session['id']}/files",
        headers=headers,
        files={
            "file": (
                "resume.docx",
                b"not a valid DOCX document",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert response.status_code == 422
    assert response.status_code == 422


def test_profile_processing_completes_and_preserves_edit(client):
    token = issue_token(client, "profile-int@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session = client.post("/api/v1/profile/sessions", headers=headers).json()

    upload = client.post(
        f"/api/v1/profile/sessions/{session['id']}/files",
        headers=headers,
        files={"file": ("resume.txt", b"Python engineer", "text/plain")},
    )
    assert upload.status_code == 202
    for _ in range(20):
        profile = client.get("/api/v1/profile", headers=headers)
        if profile.status_code == 200:
            break
        time.sleep(0.01)
    assert profile.status_code == 200

    updated = client.put(
        f"/api/v1/profile/{profile.json()['id']}", headers=headers, json={"data": {"summary": "user confirmed"}}
    )
    assert updated.status_code == 200
    assert updated.json()["data"]["summary"] == "user confirmed"


def test_profile_processing_persists_complete_structured_profile(client, monkeypatch):
    token = issue_token(client, "profile-complete@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session = client.post("/api/v1/profile/sessions", headers=headers).json()

    async def complete_profile(*args, **kwargs):
        return UserProfile(
            Name="Ada Lovelace",
            Email="ada@example.com",
            Phone="+1 555 0100",
            Location="London",
            LinkedIn="https://linkedin.example/ada",
            Summary="Python engineer",
            SoftSkills=["Communication"],
            CoreCompetences=["Technical leadership"],
            AdditionalInformations=["Available for relocation"],
            Languages=["English"],
            Certifications=[CertificateEntry(Name="Cloud Architect", Issuer="Cloud Org", Year="2024")],
            WorkExperiences=[
                WorkExperience(
                    Company="Analytical Engines",
                    Title="Engineer",
                    Summary="Built systems",
                    RealisationDescription=["Delivered a working engine"],
                )
            ],
            Education=[
                Education(
                    Institution="University",
                    Location="London",
                    Degree="BSc",
                    Field="Mathematics",
                    Year="1843",
                    Completed=True,
                )
            ],
            TotalYearsOfExperience=5,
            PreferredJobTitles=["Staff Engineer"],
            PreferredLocations=["Remote"],
            Skills=[SkillEntry(Name="Python", Level="Advanced")],
        )

    monkeypatch.setattr(profile_builder_router, "extract_profile", complete_profile)
    upload = client.post(
        f"/api/v1/profile/sessions/{session['id']}/files",
        headers=headers,
        files={"file": ("resume.txt", b"complete resume", "text/plain")},
    )

    assert upload.status_code == 202
    profile = client.get("/api/v1/profile", headers=headers)
    data = profile.json()["data"]
    assert data["email"] == "ada@example.com"
    assert data["certifications"] == [{"Name": "Cloud Architect", "Issuer": "Cloud Org", "Year": "2024"}]
    assert data["work_experiences"] == [
        {
            "Company": "Analytical Engines",
            "Location": None,
            "Title": "Engineer",
            "StartDate": None,
            "EndDate": None,
            "Summary": "Built systems",
            "RealisationDescription": ["Delivered a working engine"],
        }
    ]
    assert data["education"] == [
        {
            "Institution": "University",
            "Location": "London",
            "Degree": "BSc",
            "Field": "Mathematics",
            "Year": "1843",
            "Completed": True,
        }
    ]
    assert data["total_years_of_experience"] == 5
    assert data["preferred_job_titles"] == ["Staff Engineer"]
    assert data["skills"] == [{"Name": "Python", "Level": "Advanced"}]
    assert data["core_competences"] == ["Technical leadership"]
    assert data["additional_informations"] == ["Available for relocation"]


def test_profile_provider_failure_marks_file_and_job_failed(client, monkeypatch):
    token = issue_token(client, "profile-failure@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session = client.post("/api/v1/profile/sessions", headers=headers).json()

    async def fail_profile(*args, **kwargs):
        raise StructuredProviderError("provider unavailable")

    monkeypatch.setattr(profile_builder_router, "extract_profile", fail_profile)
    upload = client.post(
        f"/api/v1/profile/sessions/{session['id']}/files", headers=headers,
        files={"file": ("resume.txt", b"Python engineer", "text/plain")},
    ).json()
    status = client.get(f"/api/v1/processing-jobs/{upload['processing_job_id']}", headers=headers).json()
    detail = client.get(f"/api/v1/profile/sessions/{session['id']}", headers=headers).json()

    assert status["status"] == "failed"
    assert detail["status"] == "failed"
    assert detail["files"][0]["status"] == "failed"


def test_profile_invalid_structured_output_marks_processing_failed(client, monkeypatch):
    token = issue_token(client, "profile-invalid@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session = client.post("/api/v1/profile/sessions", headers=headers).json()

    async def invalid_profile(*args, **kwargs):
        raise StructuredProviderError("invalid structured output")

    monkeypatch.setattr(profile_builder_router, "extract_profile", invalid_profile)
    upload = client.post(
        f"/api/v1/profile/sessions/{session['id']}/files", headers=headers,
        files={"file": ("resume.txt", b"Python engineer", "text/plain")},
    ).json()

    status = client.get(f"/api/v1/processing-jobs/{upload['processing_job_id']}", headers=headers).json()["status"]
    assert status == "failed"
    assert client.get("/api/v1/profile", headers=headers).status_code == 404


def test_new_session_does_not_inherit_edited_profile(client, monkeypatch):
    token = issue_token(client, "independent-profiles@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    async def extract(document, output_language="English"):
        if document["name"] == "clerk.txt":
            return UserProfile(Name="Clerk", Summary="Clerk", Languages=["English"])
        return UserProfile(Name="", Summary="Driver", Languages=["French"])

    monkeypatch.setattr(profile_builder_router, "extract_profile", extract)
    old_session = client.post("/api/v1/profile/sessions", headers=headers).json()
    old_upload = client.post(
        f"/api/v1/profile/sessions/{old_session['id']}/files", headers=headers,
        files={"file": ("clerk.txt", b"Clerk", "text/plain")},
    ).json()
    old_job = client.get(f"/api/v1/processing-jobs/{old_upload['processing_job_id']}", headers=headers).json()
    old = client.patch(
        f"/api/v1/profiles/{old_job['result_id']}", headers=headers,
        json={"data": {"name": "Previous Person", "summary": "Clerk", "languages": ["English"]}},
    ).json()
    session = client.post("/api/v1/profile/sessions", headers=headers).json()
    upload = client.post(
        f"/api/v1/profile/sessions/{session['id']}/files", headers=headers,
        files={"file": ("driver.md", b"# {{FULL_NAME}}\nDriver", "text/markdown")},
    ).json()
    job = client.get(f"/api/v1/processing-jobs/{upload['processing_job_id']}", headers=headers).json()
    profile = client.get(f"/api/v1/profiles/{job['result_id']}", headers=headers).json()

    assert job["status"] == "done"
    assert profile["id"] != old["id"]
    assert profile["data"]["name"] == ""
    assert profile["data"]["summary"] == "Driver"
    assert profile["data"]["languages"] == ["French"]
    assert client.get(f"/api/v1/profiles/{old['id']}", headers=headers).json()["data"] == old["data"]
    assert client.get("/api/v1/profile", headers=headers).json()["id"] == profile["id"]


def test_same_session_reuses_profile_with_overlapping_upload_and_edit(client, monkeypatch):
    token = issue_token(client, "session-overlap@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session_id = client.post("/api/v1/profile/sessions", headers=headers).json()["id"]

    class Queue:
        async def enqueue_job(self, *args, **kwargs):
            pass

        async def aclose(self):
            pass

    async def connect():
        return Queue()

    monkeypatch.setattr(profile_builder_router.background_queue, "connect_queue", connect)
    with TestingSessionLocal() as db:
        user_id = db.get(ProfileSession, session_id).user_id

    def upload(filename):
        response = client.post(
            f"/api/v1/profile/sessions/{session_id}/files", headers=headers,
            files={"file": (filename, filename.encode(), "text/plain")},
        )
        assert response.status_code == 202
        return response.json()

    def run(job_id):
        asyncio.run(profile_builder_router._run_profile_session(
            session_id, user_id, job_id, db=TestingSessionLocal()
        ))

    first = upload("first.txt")
    second = None
    third = None
    profile_id = None
    calls = []

    async def extract(document, output_language="English"):
        nonlocal third
        name = document["name"]
        calls.append(name)
        if name == "second.txt":
            third = upload("third.txt")
            edited = client.patch(
                f"/api/v1/profiles/{profile_id}", headers=headers,
                json={"data": {"summary": "User edit"}, "label": "Driver"},
            )
            assert edited.status_code == 200
        return {
            "first.txt": UserProfile(Name="", Languages=["English"]),
            "second.txt": UserProfile(Name="Driver", Languages=["english", "French"]),
            "third.txt": UserProfile(Name="Other", Languages=["Spanish"]),
        }[name]

    monkeypatch.setattr(profile_builder_router, "extract_profile", extract)
    run(first["processing_job_id"])
    first_job = client.get(f"/api/v1/processing-jobs/{first['processing_job_id']}", headers=headers).json()
    profile_id = first_job["result_id"]
    second = upload("second.txt")
    run(second["processing_job_id"])
    assert client.get(f"/api/v1/profile/sessions/{session_id}", headers=headers).json()["status"] == "processing"
    assert third is not None
    run(third["processing_job_id"])
    run(third["processing_job_id"])

    result = client.get(f"/api/v1/processing-jobs/{third['processing_job_id']}", headers=headers).json()
    profile = client.get(f"/api/v1/profiles/{profile_id}", headers=headers).json()
    assert result["result_id"] == profile_id
    assert profile["data"]["name"] == "Driver"
    assert profile["data"]["languages"] == ["English", "French", "Spanish"]
    assert profile["data"]["summary"] == "User edit"
    assert profile["label"] == "Driver"
    assert calls == ["first.txt", "second.txt", "third.txt"]
    assert client.get(f"/api/v1/profile/sessions/{session_id}", headers=headers).json()["status"] == "completed"
    with TestingSessionLocal() as db:
        fragments = db.execute(select(ProfileFragment)).scalars().all()
        assert len(fragments) == 3


def test_upload_rejects_deleted_session_profile(client):
    token = issue_token(client, "session-deleted@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session = client.post("/api/v1/profile/sessions", headers=headers).json()
    upload = client.post(
        f"/api/v1/profile/sessions/{session['id']}/files", headers=headers,
        files={"file": ("first.txt", b"first", "text/plain")},
    ).json()
    job = client.get(f"/api/v1/processing-jobs/{upload['processing_job_id']}", headers=headers).json()
    profile_id = job["result_id"]
    assert client.delete(f"/api/v1/profiles/{profile_id}", headers=headers).status_code == 204
    response = client.post(
        f"/api/v1/profile/sessions/{session['id']}/files", headers=headers,
        files={"file": ("second.txt", b"second", "text/plain")},
    )
    assert response.status_code == 409
    assert len(client.get(f"/api/v1/profile/sessions/{session['id']}", headers=headers).json()["files"]) == 1


def test_legacy_unlinked_session_builds_new_profile(client):
    token = issue_token(client, "legacy-profile-session@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session = client.post("/api/v1/profile/sessions", headers=headers).json()
    path = f"/api/v1/profile/sessions/{session['id']}/files"
    first = client.post(path, headers=headers, files={"file": ("old.txt", b"old", "text/plain")}).json()
    old_id = client.get(f"/api/v1/processing-jobs/{first['processing_job_id']}", headers=headers).json()["result_id"]
    client.patch(f"/api/v1/profiles/{old_id}", headers=headers, json={"data": {"name": "Old"}})
    with TestingSessionLocal() as db:
        db.get(ProfileSession, session["id"]).profile_id = None
        db.commit()
    upload = client.post(
        path, headers=headers,
        files={"file": ("resume.txt", b"resume", "text/plain")},
    ).json()
    job = client.get(f"/api/v1/processing-jobs/{upload['processing_job_id']}", headers=headers).json()
    assert job["result_id"] != old_id
    new_profile = client.get(f"/api/v1/profiles/{job['result_id']}", headers=headers).json()
    assert new_profile["data"]["name"] == "Test Candidate"


def test_deletion_during_extraction_fails_without_recreating_profile(client, monkeypatch):
    token = issue_token(client, "session-delete-race@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session = client.post("/api/v1/profile/sessions", headers=headers).json()
    path = f"/api/v1/profile/sessions/{session['id']}/files"
    first = client.post(path, headers=headers, files={"file": ("first.txt", b"first", "text/plain")}).json()
    job = client.get(f"/api/v1/processing-jobs/{first['processing_job_id']}", headers=headers).json()
    profile_id = job["result_id"]

    async def delete_during_extraction(document, output_language="English"):
        assert client.delete(f"/api/v1/profiles/{profile_id}", headers=headers).status_code == 204
        return UserProfile(Name="New")

    monkeypatch.setattr(profile_builder_router, "extract_profile", delete_during_extraction)
    second = client.post(path, headers=headers, files={"file": ("second.txt", b"second", "text/plain")}).json()
    result = client.get(f"/api/v1/processing-jobs/{second['processing_job_id']}", headers=headers).json()
    assert result["status"] == "failed"
    assert client.get("/api/v1/profiles", headers=headers).json() == []


def test_transient_retry_creates_one_profile_and_fragment(client, monkeypatch):
    token = issue_token(client, "session-retry@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session_id = client.post("/api/v1/profile/sessions", headers=headers).json()["id"]

    class Queue:
        async def enqueue_job(self, *args, **kwargs):
            pass

        async def aclose(self):
            pass

    async def connect():
        return Queue()

    monkeypatch.setattr(profile_builder_router.background_queue, "connect_queue", connect)
    upload = client.post(
        f"/api/v1/profile/sessions/{session_id}/files", headers=headers,
        files={"file": ("resume.txt", b"resume", "text/plain")},
    ).json()
    with TestingSessionLocal() as db:
        user_id = db.get(ProfileSession, session_id).user_id
    attempts = 0

    async def extract(document, output_language="English"):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TimeoutError("temporary")
        return UserProfile(Name="Recovered")

    monkeypatch.setattr(profile_builder_router, "extract_profile", extract)
    with pytest.raises(TimeoutError):
        asyncio.run(profile_builder_router._run_profile_session(
            session_id, user_id, upload["processing_job_id"], db=TestingSessionLocal(), retry_transient=True
        ))
    asyncio.run(profile_builder_router._run_profile_session(
        session_id, user_id, upload["processing_job_id"], db=TestingSessionLocal(), retry_transient=False
    ))
    result = client.get(f"/api/v1/processing-jobs/{upload['processing_job_id']}", headers=headers).json()
    assert result["status"] == "done"
    assert client.get(f"/api/v1/profiles/{result['result_id']}", headers=headers).json()["data"]["name"] == "Recovered"
    assert len(client.get("/api/v1/profiles", headers=headers).json()) == 1
    with TestingSessionLocal() as db:
        assert len(db.execute(select(ProfileFragment)).scalars().all()) == 1


def test_exhausted_job_does_not_fail_another_pending_upload(client, monkeypatch):
    token = issue_token(client, "session-exhausted@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session_id = client.post("/api/v1/profile/sessions", headers=headers).json()["id"]

    class Queue:
        async def enqueue_job(self, *args, **kwargs):
            pass

        async def aclose(self):
            pass

    async def connect():
        return Queue()

    monkeypatch.setattr(profile_builder_router.background_queue, "connect_queue", connect)
    path = f"/api/v1/profile/sessions/{session_id}/files"
    first = client.post(path, headers=headers, files={"file": ("first.txt", b"first", "text/plain")}).json()
    second = client.post(path, headers=headers, files={"file": ("second.txt", b"second", "text/plain")}).json()
    with TestingSessionLocal() as db:
        job = db.get(ProcessingJob, first["processing_job_id"])
        outbox = db.get(ProcessingOutbox, first["processing_job_id"])
        _fail_exhausted(db, job, outbox)
    detail = client.get(f"/api/v1/profile/sessions/{session_id}", headers=headers).json()
    statuses = {file["id"]: file["status"] for file in detail["files"]}
    assert statuses == {first["file_id"]: "failed", second["file_id"]: "pending"}
    assert detail["status"] == "processing"


def test_first_document_with_tagline_wins_and_headline_titles_stay_first(client, monkeypatch):
    token = issue_token(client, "profile-tagline-merge@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session_id = client.post("/api/v1/profile/sessions", headers=headers).json()["id"]

    async def extract(document, output_language="English"):
        return {
            "plain.txt": UserProfile(Name="Ada", PreferredJobTitles=["Senior .NET Developer", "Cloud Architect"]),
            "tagged.txt": UserProfile(
                Name="Ada", Tagline="Building reliable cloud services · C# · Azure",
                PreferredJobTitles=["Software Engineer", "Senior .NET Developer"],
            ),
            "other.txt": UserProfile(Name="Ada", Tagline="C# · .NET · SQL", PreferredJobTitles=["Team Lead"]),
        }[document["name"]]

    monkeypatch.setattr(profile_builder_router, "extract_profile", extract)
    for filename in ("plain.txt", "tagged.txt", "other.txt"):
        response = client.post(
            f"/api/v1/profile/sessions/{session_id}/files", headers=headers,
            files={"file": (filename, filename.encode(), "text/plain")},
        )
        assert response.status_code == 202

    data = client.get("/api/v1/profile", headers=headers).json()["data"]
    assert data["tagline"] == "Building reliable cloud services · C# · Azure"
    assert data["preferred_job_titles"] == [
        "Senior .NET Developer", "Cloud Architect", "Software Engineer", "Team Lead"
    ]


def test_cleared_tagline_survives_reprocessing(client, monkeypatch):
    token = issue_token(client, "profile-tagline-edit@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session_id = client.post("/api/v1/profile/sessions", headers=headers).json()["id"]

    async def extract(document, output_language="English"):
        return UserProfile(Name="Ada", Tagline="C# · .NET")

    monkeypatch.setattr(profile_builder_router, "extract_profile", extract)

    def upload(filename):
        assert client.post(
            f"/api/v1/profile/sessions/{session_id}/files", headers=headers,
            files={"file": (filename, b"resume", "text/plain")},
        ).status_code == 202

    upload("first.txt")
    profile = client.get("/api/v1/profile", headers=headers).json()
    assert profile["data"]["tagline"] == "C# · .NET"
    cleared = client.patch(f"/api/v1/profiles/{profile['id']}", headers=headers, json={"data": {"tagline": ""}})
    assert cleared.status_code == 200
    upload("second.txt")
    assert client.get("/api/v1/profile", headers=headers).json()["data"]["tagline"] == ""
