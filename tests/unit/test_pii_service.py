import re

import pytest
from fastapi import HTTPException

from pii_service import app as service


class FakeTokenizer:
    def __call__(self, text, **_kwargs):
        return {"offset_mapping": [match.span() for match in re.finditer(r"\S+", text)]}


class FakeModel:
    def predict_entities(self, text, labels, threshold):
        spans = []
        for match in re.finditer("Alice Smith", text):
            spans.append({"start": match.start(), "end": match.end(), "label": "person"})
        return spans


def test_detection_preserves_offsets_across_overlapping_windows(monkeypatch):
    monkeypatch.setattr(service, "tokenizer", FakeTokenizer())
    monkeypatch.setattr(service, "model", FakeModel())
    text = "word " * 190 + "Alice Smith " + "word " * 200 + "Alice Smith"

    spans = service._detect(text)

    assert spans == [
        {"start": match.start(), "end": match.end(), "label": "PERSON"}
        for match in re.finditer("Alice Smith", text)
    ]


@pytest.mark.asyncio
async def test_invalid_detector_output_fails_without_exposing_text(monkeypatch, caplog):
    class InvalidModel:
        def predict_entities(self, text, labels, threshold):
            return [{"start": 0, "end": len(text) + 1, "label": "person"}]

    monkeypatch.setattr(service, "tokenizer", FakeTokenizer())
    monkeypatch.setattr(service, "model", InvalidModel())
    with pytest.raises(HTTPException) as exc:
        await service.detect(service.DetectRequest(text="Alice Smith"))

    assert exc.value.status_code == 503
    assert "Alice Smith" not in str(exc.value.detail)
    assert "Alice Smith" not in caplog.text
