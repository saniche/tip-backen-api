import time

from tests.keycloak_stub import issue_token


def _profile_and_match(client, email, url):
    token = issue_token(client, email)[
        "access_token"
    ]
    headers = {"Authorization": f"Bearer {token}"}
    client.post("/api/v1/profile", headers=headers, json={"data": {
        "summary": "Python engineer", "skills": ["Python"], "WorkExperiences": [{"Title": "Engineer"}]
    }})
    job = client.post(
        "/api/v1/jobs/normalize", headers=headers, json={"url": url, "content": "Python", "title": "Python Engineer"}
    )
    report = client.post("/api/v1/matching", headers=headers, json={"job_ids": [job.json()["id"]]}).json()
    detail = client.get(f"/api/v1/matching/reports/{report['result_id']}", headers=headers).json()
    return headers, detail["results"][0]["id"]


def test_cv_contract_supports_group_all_and_owner_scoped_crud(client):
    headers, matching_id = _profile_and_match(client, "cv-contract@example.com", "https://jobs.test/cv-contract")
    response = client.post(
        "/api/v1/cv/tailor", headers=headers, json={"matching_ids": [matching_id], "mode": "group_all"}
    )
    assert response.status_code == 202
    status = None
    for _ in range(20):
        status = client.get(f"/api/v1/processing-jobs/{response.json()['id']}", headers=headers)
        if status.json().get("result_id"):
            break
        time.sleep(0.01)
    cv_id = status.json()["result_id"]
    assert client.get("/api/v1/cv", headers=headers).status_code == 200
    assert client.get(f"/api/v1/cv/{cv_id}", headers=headers).status_code == 200
    assert client.get(f"/api/v1/cv/{cv_id}/download", headers=headers).status_code == 200
    assert client.delete(f"/api/v1/cv/{cv_id}", headers=headers).status_code == 204


def test_cv_contract_denies_cross_owner_access(client):
    owner_headers, matching_id = _profile_and_match(client, "cv-owner@example.com", "https://jobs.test/cv-owner")
    other_token = issue_token(client, "cv-other@example.com")["access_token"]
    other_headers = {"Authorization": f"Bearer {other_token}"}
    response = client.post("/api/v1/cv/tailor", headers=owner_headers, json={"matching_id": matching_id})
    for _ in range(20):
        status = client.get(f"/api/v1/processing-jobs/{response.json()['id']}", headers=owner_headers)
        if status.json().get("result_id"):
            break
        time.sleep(0.01)
    assert client.get(f"/api/v1/cv/{status.json()['result_id']}", headers=other_headers).status_code == 404


def test_cv_style_is_optional_validated_and_documented(client):
    headers, matching_id = _profile_and_match(client, "cv-style-contract@example.com", "https://jobs.test/cv-style")
    assert client.post("/api/v1/cv/tailor", headers=headers, json={"matching_id": matching_id}).status_code == 202
    for style in ("detailed", "simple"):
        response = client.post(
            "/api/v1/cv/tailor", headers=headers, json={"matching_id": matching_id, "cv_style": style}
        )
        assert response.status_code == 202
    invalid = client.post("/api/v1/cv/tailor", headers=headers, json={"matching_id": matching_id, "cv_style": "fancy"})
    assert invalid.status_code == 422

    schemas = client.app.openapi()["components"]["schemas"]
    for name in ("CvTailoringRequest", "TailoringRequestIn"):
        assert "cv_style" not in schemas[name].get("required", [])
        assert schemas[name]["properties"]["cv_style"]["default"] == "detailed"
    assert "cv_style" in schemas["TailoringRequestSummaryResponse"]["required"]
    assert set(schemas["CvStyle"]["enum"]) == {"detailed", "simple"}


def test_cv_llm_output_validation_rejects_discarded_or_unknown_fields():
    import pytest
    from pydantic import ValidationError

    from cv.cv_tailoring import CvOutput

    valid = {
        "headline_titles": [], "tagline": None, "keywords": [], "summary": "", "skill_lines": [],
        "core_competencies": [], "roles": [{"index": 0, "title": "T", "summary": None, "bullets": []}],
    }
    assert CvOutput.model_validate(valid).roles[0].index == 0
    for extra in ({"target_role": "x"}, {"education": []}):
        with pytest.raises(ValidationError):
            CvOutput.model_validate({**valid, **extra})
    with pytest.raises(ValidationError):
        CvOutput.model_validate({**valid, "roles": [{**valid["roles"][0], "company": "Acme"}]})
