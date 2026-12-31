import json

import pytest
from pydantic import BaseModel

import shared.llm_structured as llm
import shared.pii as pii


class Output(BaseModel):
    value: str


@pytest.mark.asyncio
async def test_structured_profile_masks_known_values_and_restores_exact_spelling(monkeypatch):
    monkeypatch.setenv("PII_DETECTOR", "gliner")

    async def forbidden(_text):
        raise AssertionError("GLiNER must not be used for structured profiles")

    monkeypatch.setattr(pii, "_gliner_spans", forbidden)
    original = {
        "profile": {
            "Name": "Ada Lovelace",
            "Email": "Ada@example.test",
            "Phone": "+1 (613) 555-0199",
            "LinkedIn": "https://linkedin.com/in/ada",
            "Summary": "Ada works at Acme in Ottawa. Call 1-613-555-0199.",
            "source": "Ada Lovelace resume.pdf",
        },
        "job": {"title": "Engineer"},
    }
    masked, tokenizer = await pii.tokenize_input(json.dumps(original), "job_matching")
    visible = pii._TOKEN.sub("", masked)  # placeholder IDs are random hex and may contain digits like 613
    for secret in ("Ada", "Lovelace", "Ada@example.test", "613", "linkedin.com"):
        assert secret not in visible
    data = json.loads(masked)
    assert data["profile"]["Summary"].endswith(" in Ottawa. Call " + data["profile"]["Summary"].split("Call ")[1])
    assert "Acme" in data["profile"]["Summary"]
    assert "source" not in data["profile"]
    restored, warning = tokenizer.restore(data["profile"]["Summary"])
    assert restored == original["profile"]["Summary"]
    assert warning is False


@pytest.mark.asyncio
async def test_unstructured_names_and_overlapping_spans_are_fully_masked(monkeypatch):
    monkeypatch.setenv("PII_DETECTOR", "code")
    text = "Name: Ada Lovelace\nAda Lovelace: Ada@example.test\nPhone: +1 (613) 555-0199\n"
    tokenizer = pii.Tokenizer()
    masked = await tokenizer.mask(text, unstructured=True)
    assert all(value not in masked for value in ("Ada", "Lovelace", "Ada@example.test", "613"))
    assert tokenizer.restore(masked) == (text, False)
    assert pii._merge_spans([pii.Span(0, 5, "PERSON", 0), pii.Span(3, 10, "EMAIL", 1)], 10) == [
        pii.Span(0, 10, "PERSON", 0)
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("known_phone", [False, True])
async def test_phone_after_date_is_masked_in_full(monkeypatch, newline, known_phone):
    monkeypatch.setenv("PII_DETECTOR", "code")
    text = f"Date of birth: 1990-01-01{newline}613-555-0199"
    tokenizer = pii.Tokenizer({"Phone": "613-555-0199"} if known_phone else None)
    masked = await tokenizer.mask(text, unstructured=True)
    assert "1990-01-01" not in masked
    assert "613" not in masked and "0199" not in masked
    assert tokenizer.restore(masked) == (text, False)


@pytest.mark.asyncio
async def test_style_reference_uses_gliner_but_structured_profile_does_not(monkeypatch):
    monkeypatch.setenv("PII_DETECTOR", "gliner")
    calls = []

    async def detect(text):
        calls.append(text)
        return [pii.Span(0, 8, "PERSON", 3)]

    monkeypatch.setattr(pii, "_gliner_spans", detect)
    context = {
        "profile": {"Name": "Candidate", "Summary": "Reference Jane Doe."},
        "style_reference": "Jane Doe writes clearly.",
    }
    masked, tokenizer = await pii.tokenize_input(json.dumps(context), "cv_tailoring")
    assert calls == ["Jane Doe writes clearly."]
    assert "Jane Doe" not in masked
    assert tokenizer.restore(json.loads(masked)["profile"]["Summary"])[0] == "Reference Jane Doe."


@pytest.mark.asyncio
async def test_privacy_boundary_blocks_failed_detector_without_calling_provider(monkeypatch):
    monkeypatch.setenv("PII_DETECTOR", "gliner")

    async def fail(_text):
        raise pii.PrivacyError("Local PII detector is unavailable or returned invalid data.")

    monkeypatch.setattr(pii, "_gliner_spans", fail)

    class Provider(llm.StructuredLLMProvider):
        async def complete(self, *args, **kwargs):
            raise AssertionError("Provider must not be called")

    llm.set_llm_provider(Provider())
    try:
        with pytest.raises(llm.StructuredProviderError, match="unavailable"):
            await llm.call_openai_structured("system", "Name: Ada Lovelace", Output, operation="profile_builder")
    finally:
        llm.set_llm_provider(None)


@pytest.mark.asyncio
async def test_provider_receives_tokens_and_restores_output(monkeypatch):
    monkeypatch.setenv("PII_DETECTOR", "code")
    captured = {}

    class Provider(llm.StructuredLLMProvider):
        async def complete(self, system, user, schema_model, *, operation, model=None):
            captured["input"] = user
            data = json.loads(user)
            return schema_model(value=data["profile"]["Name"])

    llm.set_llm_provider(Provider())
    try:
        output = await llm.call_openai_structured(
            "system", json.dumps({"profile": {"Name": "Ada Lovelace"}}), Output, operation="cv_tailoring"
        )
    finally:
        llm.set_llm_provider(None)
    assert output.value == "Ada Lovelace"
    assert "Ada" not in captured["input"]


@pytest.mark.asyncio
async def test_unresolved_tokens_are_reported(monkeypatch):
    monkeypatch.setenv("PII_DETECTOR", "code")

    class Provider(llm.StructuredLLMProvider):
        async def complete(self, system, user, schema_model, *, operation, model=None):
            return schema_model(value="{{PII_PERSON_BROKEN_1}}")

    llm.set_llm_provider(Provider())
    token = llm.begin_privacy_warnings()
    try:
        result = await llm.call_openai_structured(
            "system", json.dumps({"profile": {"Name": "Ada Lovelace"}}), Output, operation="job_matching"
        )
        assert result.value == "{{PII_PERSON_BROKEN_1}}"
        assert llm.privacy_warning() is not None
    finally:
        llm.end_privacy_warnings(token)
        llm.set_llm_provider(None)


@pytest.mark.asyncio
async def test_unresolved_tokens_fail_without_warning_collector():
    class Provider(llm.StructuredLLMProvider):
        async def complete(self, system, user, schema_model, *, operation, model=None):
            return schema_model(value="{{PII_PERSON_BROKEN_1}}")

    llm.set_llm_provider(Provider())
    try:
        with pytest.raises(llm.StructuredProviderError, match="unresolved privacy placeholders"):
            await llm.call_openai_structured(
                "system", json.dumps({"profile": {"Name": "Ada Lovelace"}}), Output, operation="job_matching"
            )
    finally:
        llm.set_llm_provider(None)


@pytest.mark.asyncio
async def test_unresolved_tokens_in_output_keys_fail():
    class MappingOutput(BaseModel):
        values: dict[str, str]

    class Provider(llm.StructuredLLMProvider):
        async def complete(self, system, user, schema_model, *, operation, model=None):
            return schema_model(values={"{{PII_PERSON_BROKEN_1}}": "value"})

    llm.set_llm_provider(Provider())
    try:
        with pytest.raises(llm.StructuredProviderError, match="unresolved privacy placeholders"):
            await llm.call_openai_structured("system", '{"profile": {}}', MappingOutput, operation="job_matching")
    finally:
        llm.set_llm_provider(None)


@pytest.mark.asyncio
async def test_tagline_is_masked_and_restored_like_other_profile_fields(monkeypatch):
    monkeypatch.setenv("PII_DETECTOR", "code")
    captured = {}

    class Provider(llm.StructuredLLMProvider):
        async def complete(self, system, user, schema_model, *, operation, model=None):
            captured["input"] = user
            return schema_model(value=json.loads(user)["profile"]["Tagline"])

    llm.set_llm_provider(Provider())
    try:
        output = await llm.call_openai_structured(
            "system",
            json.dumps({"profile": {"Name": "Ada Lovelace", "Tagline": "Ada Lovelace · C# · Azure"}}),
            Output,
            operation="cv_tailoring",
        )
    finally:
        llm.set_llm_provider(None)
    assert "Lovelace" not in captured["input"]
    assert "C# · Azure" in captured["input"] or "C# \\u00b7 Azure" in captured["input"]
    assert output.value == "Ada Lovelace · C# · Azure"


@pytest.mark.asyncio
async def test_identity_seeds_masking_without_being_sent(monkeypatch):
    monkeypatch.setenv("PII_DETECTOR", "code")
    context = {"profile": {"summary": "Ada Lovelace builds backend APIs."}}
    masked, tokenizer = await pii.tokenize_input(
        json.dumps(context), "cv_tailoring", {"Name": "Ada Lovelace"}
    )
    assert "Ada" not in masked and "Lovelace" not in masked
    assert list(json.loads(masked)["profile"]) == ["summary"]
    assert tokenizer.restore(json.loads(masked)) == (context, False)
