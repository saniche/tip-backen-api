import time

import cv.cv_tailoring_router as cv_tailoring_router
from cv.cv_tailoring import EmptyExperienceError
from shared import storage
from tests.keycloak_stub import issue_token

API = "/api/v1"


def _matches(client, email, count=1):
    token = issue_token(client, email)["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    user_id = client.post(
        f"{API}/profile", headers=headers, json={"data": {
            "summary": "Python engineer", "skills": ["Python"], "WorkExperiences": [{"Title": "Engineer"}]
        }}
    ).json()["user_id"]
    jobs = [
        client.post(
            f"{API}/jobs/normalize",
            headers=headers,
            json={"url": f"https://jobs.test/{email}/{i}", "content": "Python", "title": "Python Engineer"},
        ).json()["id"]
        for i in range(count)
    ]
    report = client.post(f"{API}/matching", headers=headers, json={"job_ids": jobs}).json()
    results = client.get(f"{API}/matching/reports/{report['result_id']}", headers=headers).json()["results"]
    return headers, user_id, [item["id"] for item in results]


def _blobs(user_id):
    root = storage._local_blob_path(user_id)
    return [path.relative_to(root.parent).as_posix() for path in root.rglob("*") if path.is_file()]


def test_deleting_a_tailored_cv_also_deletes_its_stored_file(client):
    headers, user_id, matchings = _matches(client, "legacy-delete@example.com")
    job = client.post(f"{API}/cv/tailor", headers=headers, json={"matching_id": matchings[0]}).json()
    for _ in range(20):
        result_id = client.get(f"{API}/processing-jobs/{job['id']}", headers=headers).json().get("result_id")
        if result_id:
            break
        time.sleep(0.01)
    assert len(_blobs(user_id)) == 1

    assert client.delete(f"{API}/cv/{result_id}", headers=headers).status_code == 204

    assert _blobs(user_id) == []
    assert client.get(f"{API}/cv", headers=headers).json() == []


def test_group_all_builds_one_cv_from_the_whole_group(client, monkeypatch):
    headers, user_id, matchings = _matches(client, "legacy-group@example.com", count=2)
    captured = []
    original = cv_tailoring_router.build_tailored_cv

    async def spy(profile, job_data, **kwargs):
        captured.append((job_data, kwargs))
        return await original(profile, job_data, **kwargs)

    monkeypatch.setattr(cv_tailoring_router, "build_tailored_cv", spy)
    job = client.post(f"{API}/cv/tailor", headers=headers, json={"matching_ids": matchings, "mode": "group_all"}).json()

    assert client.get(f"{API}/processing-jobs/{job['id']}", headers=headers).json()["status"] == "done"
    assert len(captured) == 1 and captured[0][0].title == "Python Engineer"
    assert captured[0][1]["cv_style"] == "detailed" and captured[0][1]["profile_language"] == "English"
    assert captured[0][1]["posting_count"] == 2 and captured[0][1]["posting_titles"] == ["Python Engineer"]
    cvs = client.get(f"{API}/cv", headers=headers).json()
    assert len(cvs) == 1 and cvs[0]["target_job_ids"] and len(cvs[0]["target_job_ids"]) == 2
    assert all("/" not in key.split("/", 2)[-1] for key in _blobs(user_id))  # file name has no path separators


def test_validation_failures_are_reported_with_a_specific_message(client, monkeypatch):
    headers, user_id, matchings = _matches(client, "legacy-grounding@example.com")

    async def ungrounded(*args, **kwargs):
        raise EmptyExperienceError("The generated CV has no valid experience entries.")

    monkeypatch.setattr(cv_tailoring_router, "build_tailored_cv", ungrounded)
    job = client.post(f"{API}/cv/tailor", headers=headers, json={"matching_id": matchings[0]}).json()
    status = client.get(f"{API}/processing-jobs/{job['id']}", headers=headers).json()

    assert status["status"] == "failed"
    assert status["error"].startswith("CV validation failed")
    assert "no valid experience entries" in status["error"]
