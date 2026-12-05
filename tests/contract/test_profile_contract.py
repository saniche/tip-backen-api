from tests.keycloak_stub import issue_token


def test_profile_session_upload_and_edit_preserves_profile(client):
    token = issue_token(client, "profile@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    session = client.post("/api/v1/profile/sessions", headers=headers)
    assert session.status_code == 201
    uploaded = client.post(
        f"/api/v1/profile/sessions/{session.json()['id']}/files",
        headers=headers,
        files={"file": ("resume.txt", b"Python engineer", "text/plain")},
    )
    assert uploaded.status_code == 202
    profile = client.get("/api/v1/profile", headers=headers)
    assert profile.status_code == 200
    updated = client.put(
        f"/api/v1/profile/{profile.json()['id']}", headers=headers, json={"data": {"summary": "confirmed"}}
    )
    assert updated.status_code == 200
    assert updated.json()["data"]["summary"] == "confirmed"


def test_profile_endpoints_read_edit_and_clear_tagline(client):
    token = issue_token(client, "profile-tagline@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post("/api/v1/profile", headers=headers, json={"data": {"summary": "Python engineer"}})
    assert created.status_code == 201
    profile_id = created.json()["id"]
    assert "tagline" not in client.get(f"/api/v1/profiles/{profile_id}", headers=headers).json()["data"]

    put = client.put(
        f"/api/v1/profile/{profile_id}", headers=headers,
        json={"data": {"tagline": "  Building reliable APIs\n· Python  "}},
    )
    assert put.status_code == 200
    assert put.json()["data"]["tagline"] == "Building reliable APIs · Python"
    assert client.get("/api/v1/profile", headers=headers).json()["data"]["tagline"] == "Building reliable APIs · Python"

    cleared = client.patch(f"/api/v1/profiles/{profile_id}", headers=headers, json={"data": {"tagline": ""}})
    assert cleared.status_code == 200
    assert cleared.json()["data"]["tagline"] == ""
    assert cleared.json()["data"]["summary"] == "Python engineer"

    nulled = client.patch(f"/api/v1/profiles/{profile_id}", headers=headers, json={"data": {"tagline": None}})
    assert nulled.status_code == 200
    assert nulled.json()["data"]["tagline"] == ""


def test_profile_endpoints_reject_non_string_tagline(client):
    token = issue_token(client, "profile-tagline-invalid@example.com")["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    created = client.post("/api/v1/profile", headers=headers, json={"data": {"summary": "Python engineer"}})
    profile_id = created.json()["id"]

    assert client.patch(
        f"/api/v1/profiles/{profile_id}", headers=headers, json={"data": {"tagline": ["C#"]}}
    ).status_code == 422
    assert client.put(
        f"/api/v1/profile/{profile_id}", headers=headers, json={"data": {"tagline": 3}}
    ).status_code == 422
    assert client.post("/api/v1/profile", headers=headers, json={"data": {"tagline": {"x": 1}}}).status_code == 422
