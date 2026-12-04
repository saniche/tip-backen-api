import asyncio
import json

import httpx
import pytest

from shared import pii


@pytest.mark.asyncio
async def test_concurrent_calls_keep_placeholder_maps_separate(monkeypatch):
    monkeypatch.setenv("PII_DETECTOR", "code")
    profiles = [{"Name": "Alice Smith"}, {"Name": "Bob Jones"}]
    results = await asyncio.gather(
        *(pii.tokenize_input(json.dumps({"profile": profile}), "cv_tailoring") for profile in profiles)
    )

    (first_input, first), (second_input, second) = results
    first_token = json.loads(first_input)["profile"]["Name"]
    second_token = json.loads(second_input)["profile"]["Name"]
    assert first_token != second_token
    assert first.restore(first_token) == ("Alice Smith", False)
    assert second.restore(second_token) == ("Bob Jones", False)
    assert first.restore(second_token) == (second_token, True)


@pytest.mark.asyncio
async def test_detector_unavailable_only_blocks_unstructured_inputs(monkeypatch):
    monkeypatch.setenv("PII_DETECTOR", "gliner")

    async def unavailable(_text):
        raise pii.PrivacyError("Local PII detector is unavailable or returned invalid data.")

    monkeypatch.setattr(pii, "_gliner_spans", unavailable)
    structured = json.dumps({"profile": {"Name": "Alice Smith"}})
    masked, tokenizer = await pii.tokenize_input(structured, "job_matching")
    assert "Alice Smith" not in masked
    assert tokenizer.restore(json.loads(masked)["profile"]["Name"]) == ("Alice Smith", False)

    with pytest.raises(pii.PrivacyError, match="unavailable"):
        await pii.tokenize_input(
            json.dumps({"profile": {"Name": "Alice Smith"}, "style_reference": "A style sample."}),
            "cv_tailoring",
        )


@pytest.mark.asyncio
async def test_invalid_service_spans_fail_closed(monkeypatch):
    monkeypatch.setenv("PII_SERVICE_URL", "http://pii-service:8000")

    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def post(self, url, json):
            return httpx.Response(
                200,
                json={"spans": [{"start": 0, "end": len(json["text"]) + 1, "label": "PERSON"}]},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(pii.httpx, "AsyncClient", Client)
    with pytest.raises(pii.PrivacyError, match="invalid spans"):
        await pii._gliner_spans("Alice Smith")
