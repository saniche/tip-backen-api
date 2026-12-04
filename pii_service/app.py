"""Internal, offline GLiNER detector for unstructured profile text."""

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger("pii-service")
MODEL_PATH = os.environ.get("PII_MODEL_PATH", "/opt/models/pii")
TOKENIZER_PATH = os.environ.get("PII_TOKENIZER_PATH", "/opt/models/tokenizer")
LABELS = {
    "person": "PERSON",
    "street address": "ADDRESS",
    "date of birth": "DOB",
    "passport number": "IDENTIFIER",
    "social security number": "IDENTIFIER",
    "national id number": "IDENTIFIER",
    "driver's license number": "IDENTIFIER",
    "social media handle": "URL",
}
WINDOW = 192
OVERLAP = 48
model = None
tokenizer = None
semaphore = asyncio.Semaphore(1)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global model, tokenizer
    from gliner import GLiNER
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(TOKENIZER_PATH, local_files_only=True, use_fast=True)
    if not tokenizer.is_fast:
        raise RuntimeError("The PII service requires a tokenizer with character offsets.")
    model = GLiNER.from_pretrained(MODEL_PATH, local_files_only=True)
    model.eval()
    yield
    model = None
    tokenizer = None


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


class DetectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=1_000_000)


def _chunks(text: str, offsets: list[tuple[int, int]]):
    start = 0
    while start < len(offsets):
        end = min(start + WINDOW, len(offsets))
        first, last = offsets[start][0], offsets[end - 1][1]
        if first < last:
            yield first, text[first:last]
        if end == len(offsets):
            break
        start = end - OVERLAP


def _detect(text: str) -> list[dict]:
    offsets = tokenizer(text, add_special_tokens=False, return_offsets_mapping=True)["offset_mapping"]
    spans = set()
    for offset, chunk in _chunks(text, offsets):
        for item in model.predict_entities(chunk, list(LABELS), threshold=0.5):
            label = LABELS.get(item["label"])
            start, end = item["start"], item["end"]
            if label is None or type(start) is not int or type(end) is not int or not 0 <= start < end <= len(chunk):
                raise ValueError("Detector produced invalid span data")
            spans.add((offset + start, offset + end, label))
    return [{"start": start, "end": end, "label": label} for start, end, label in sorted(spans)]


@app.get("/health")
def health():
    if model is None or tokenizer is None:
        raise HTTPException(503, "PII detector is not ready")
    return {"status": "ready"}


@app.post("/detect")
async def detect(payload: DetectRequest):
    if model is None or tokenizer is None:
        raise HTTPException(503, "PII detector is not ready")
    try:
        async with semaphore:
            return {"spans": await run_in_threadpool(_detect, payload.text)}
    except (ValueError, RuntimeError, TypeError, KeyError, IndexError) as error:
        logger.error("PII detection failed (error_type=%s)", type(error).__name__)
        raise HTTPException(503, "PII detection failed") from None
