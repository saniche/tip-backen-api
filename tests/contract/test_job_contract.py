from shared.models import Job, JobInterest
from tests.keycloak_stub import auth_headers, issue_token


def test_job_deduplication_filters_and_interest(client):
    token = issue_token(client, "jobs@example.com")[
        "access_token"
    ]
    headers = {"Authorization": f"Bearer {token}"}
    first = client.post(
        "/api/v1/jobs/normalize",
        headers=headers,
        json={"url": "https://jobs.test/1", "content": "Python Engineer", "company": "Acme"},
    )
    assert first.status_code == 202
    processing = client.get(f"/api/v1/processing-jobs/{first.json()['processing_job_id']}", headers=headers)
    assert processing.status_code == 200
    second = client.post(
        "/api/v1/jobs/normalize",
        headers=headers,
        json={"url": "https://jobs.test/1", "content": "Python Engineer", "company": "Acme"},
    )
    assert second.json()["status"] == "existing"
    job_id = first.json()["id"]
    assert len(client.get("/api/v1/jobs?company=Acme", headers=headers).json()) == 1
    # Normalization already created the submitter's interest, so the manual add finds it.
    assert client.post(f"/api/v1/jobs/{job_id}/interest", headers=headers).status_code == 201
    assert client.post(f"/api/v1/jobs/{job_id}/interest", headers=headers).json()["status"] == "existing"
    listed = client.get("/api/v1/jobs/interests", headers=headers).json()
    assert [item["jobId"] for item in listed["items"]] == [job_id]


def test_job_contract_supports_pagination_date_filter_and_delete_authorization(client):
    first = issue_token(client, "submitter@example.com")
    second = issue_token(client, "other@example.com")
    headers = {"Authorization": f"Bearer {first['access_token']}"}
    job = client.post(
        "/api/v1/jobs/normalize",
        headers=headers,
        json={"url": "https://jobs.test/contract", "content": "Data Engineer", "company": "Acme"},
    )
    assert job.status_code == 202
    listed = client.get("/api/v1/jobs?page=1&limit=1&saved_after=2000-01-01", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    denied = client.delete(
        f"/api/v1/jobs/{job.json()['id']}", headers={"Authorization": f"Bearer {second['access_token']}"}
    )
    assert denied.status_code == 403


def test_deleting_a_job_removes_interests_held_in_it(client, database_session):
    submitter = issue_token(client, "del-submitter@example.com")["access_token"]
    follower = issue_token(client, "del-follower@example.com")["access_token"]
    submitter_headers = {"Authorization": "Bearer " + submitter}
    follower_headers = {"Authorization": "Bearer " + follower}
    job_id = client.post(
        "/api/v1/jobs/normalize",
        headers=submitter_headers,
        json={"url": "https://jobs.test/delete-interest", "content": "Data Engineer", "company": "Acme"},
    ).json()["id"]
    assert client.post(f"/api/v1/jobs/{job_id}/interest", headers=follower_headers).status_code == 201

    deleted = client.delete(f"/api/v1/jobs/{job_id}", headers=submitter_headers)

    assert deleted.status_code == 204
    assert database_session.query(JobInterest).count() == 0
    assert client.get("/api/v1/jobs/interests", headers=follower_headers).json()["total"] == 0


def _owned_job(database_session, user_id, *, status="completed", url="https://jobs.test/header"):
    job = Job(
        url=url,
        title="Engineer",
        company="Acme",
        location="Remote",
        source="CompanyWebsite",
        posting_date="2026-10-01",
        status=status,
        submitter_id=user_id,
    )
    database_session.add(job)
    database_session.commit()
    return job.id


def test_submitter_updates_job_header(client, database_session):
    owner = issue_token(client, "header-owner@example.com")
    headers = {"Authorization": f"Bearer {owner['access_token']}"}
    job_id = _owned_job(database_session, owner["user_id"])

    response = client.patch(
        f"/api/v1/jobs/{job_id}",
        headers=headers,
        json={"title": "  Senior Engineer ", "company": None, "salary": "$120,000 CAD", "postingDate": "2026-11-15"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["salary"] == "$120,000 CAD"
    assert body["title"] == "Senior Engineer"
    assert body["company"] is None
    assert body["posting_date"] == "2026-11-15"
    assert body["location"] == "Remote"
    assert body["source"] == "CompanyWebsite"
    assert body["has_write_access"] is True
    assert client.get(f"/api/v1/jobs/{job_id}", headers=headers).json()["title"] == "Senior Engineer"
    listed = client.get("/api/v1/jobs/normalized", headers=headers).json()["items"]
    assert [(item["title"], item["postingDate"]) for item in listed] == [("Senior Engineer", "2026-11-15")]


def test_job_header_update_authorization_and_state(client, database_session):
    owner = issue_token(client, "header-owner2@example.com")
    job_id = _owned_job(database_session, owner["user_id"])
    pending_id = _owned_job(database_session, owner["user_id"], status="processing", url="https://jobs.test/pending")
    other = auth_headers(client, "header-other@example.com")
    admin = auth_headers(client, "header-admin@example.com", roles=["user", "admin"])
    owner_headers = {"Authorization": f"Bearer {owner['access_token']}"}

    assert client.patch(f"/api/v1/jobs/{job_id}", headers=other, json={"title": "X"}).status_code == 403
    assert client.patch(f"/api/v1/jobs/{job_id}", headers=admin, json={"location": "Montreal"}).status_code == 200
    assert client.patch("/api/v1/jobs/missing", headers=owner_headers, json={"title": "X"}).status_code == 404
    assert client.patch(f"/api/v1/jobs/{pending_id}", headers=owner_headers, json={"title": "X"}).status_code == 409


def test_job_header_update_validation(client, database_session):
    owner = issue_token(client, "header-owner3@example.com")
    headers = {"Authorization": f"Bearer {owner['access_token']}"}
    job_id = _owned_job(database_session, owner["user_id"])

    for payload in (
        {},
        {"url": "https://elsewhere.test"},
        {"summary": "changed"},
        {"title": ""},
        {"title": "   "},
        {"title": None},
        {"postingDate": "not-a-date"},
    ):
        response = client.patch(f"/api/v1/jobs/{job_id}", headers=headers, json=payload)
        assert response.status_code == 422, payload
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert client.get(f"/api/v1/jobs/{job_id}", headers=headers).json()["title"] == "Engineer"
