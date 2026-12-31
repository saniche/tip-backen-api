"""Best-effort local PII detection and reversible, call-scoped tokenization."""

import json
import os
import re
import uuid
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx


class PrivacyError(Exception):
    """The privacy boundary could not safely process a request."""


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    label: str
    priority: int


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.I)
_URL = re.compile(
    r"(?:(?:https?://|www\.)[^\s<>\"')\]]+|(?:linkedin\.com/in|github\.com|gitlab\.com)/[\w./-]+)",
    re.I,
)
_PHONE = re.compile(r"(?<!\w)(?:\+\d{1,3}[ \t.-]?)?(?:\(?\d{2,4}\)?[ \t.-]?){2,4}\d{2,4}(?!\w)")
_POSTAL = re.compile(r"\b[A-CEGHJ-NPR-TVXY]\d[A-CEGHJ-NPR-TV-Z][ -]?\d[A-CEGHJ-NPR-TV-Z]\d\b", re.I)
_ADDRESS = re.compile(
    r"\b\d{1,6}\s+(?:(?:[\wÀ-ÿ.'-]+\s+){0,5}"
    r"(?:street|st|road|rd|avenue|ave|boulevard|blvd|drive|dr|lane|ln)"
    r"|(?:rue|chemin|avenue|boulevard)\s+(?:[\wÀ-ÿ.'-]+\s*){1,5})\b\.?",
    re.I,
)
_DOB = re.compile(
    r"\b(?:date of birth|date de naissance|dob|born|né(?:e)? le)\s*[:\-]?\s*"
    r"\d{1,4}[\s/.-][\wÀ-ÿ]{1,12}[\s/.-]\d{2,4}\b",
    re.I,
)
_IDENTIFIER = re.compile(
    r"\b(?:sin|social insurance number|nas|numéro d'assurance sociale|passport|passeport|"
    r"national id|identity card|driver'?s licen[cs]e)\s*[:#-]?\s*[A-Z0-9][A-Z0-9 -]{4,20}",
    re.I,
)
_LABELLED_NAME = re.compile(
    r"(?im)^\s*(?:name|full name|nom|nom complet)\s*:\s*([^\n\r|,;]{2,80})"
)
_TOKEN = re.compile(r"\{\{PII_[A-Z]+_[A-F0-9]{12}_\d+\}\}")
_TOKEN_LIKE = re.compile(r"\{\{PII_[^{}\r\n]{1,100}\}\}", re.I)
_TOKEN_REMAINDER = re.compile(r"\bPII_[A-Z0-9_]{3,100}\b", re.I)
_ALLOWED_LABELS = {"PERSON", "EMAIL", "PHONE", "ADDRESS", "URL", "DOB", "IDENTIFIER", "POSTAL"}
_FIELD_LABELS = {
    "name": "PERSON",
    "firstname": "PERSON",
    "lastname": "PERSON",
    "fullname": "PERSON",
    "email": "EMAIL",
    "phone": "PHONE",
    "linkedin": "URL",
    "address": "ADDRESS",
    "streetaddress": "ADDRESS",
    "dateofbirth": "DOB",
    "dob": "DOB",
    "passport": "IDENTIFIER",
    "sin": "IDENTIFIER",
}


def _key(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def _code_spans(text: str, known: list[tuple[str, str]]) -> list[Span]:
    spans = []
    for label, pattern in (
        ("EMAIL", _EMAIL), ("URL", _URL), ("PHONE", _PHONE), ("POSTAL", _POSTAL),
        ("ADDRESS", _ADDRESS), ("DOB", _DOB), ("IDENTIFIER", _IDENTIFIER),
    ):
        for match in pattern.finditer(text):
            if label == "PHONE" and not 10 <= len(re.sub(r"\D", "", match.group())) <= 15:
                continue
            spans.append(Span(match.start(), match.end(), label, 1))
    for match in _LABELLED_NAME.finditer(text):
        spans.append(Span(match.start(1), match.end(1), "PERSON", 2))
    for value, label in known:
        if label == "PHONE":
            digits = re.sub(r"\D", "", value)
            if len(digits) >= 10:
                body = r"[ \t().-]*".join(re.escape(digit) for digit in digits)
                pattern = r"(?<!\w)\+?" + body + r"(?!\w)"
            else:
                continue
        else:
            pattern = r"(?<!\w)" + re.escape(value) + r"(?!\w)"
        for match in re.finditer(pattern, text, re.I):
            spans.append(Span(match.start(), match.end(), label, 0))
    return spans


def _header_names(text: str) -> list[Span]:
    lines = text.splitlines(keepends=True)
    hints = " ".join(match.group().casefold() for regex in (_EMAIL, _URL) for match in regex.finditer(text))
    hints = re.sub(r"[^a-zà-ÿ]", "", hints)
    spans = []
    offset = 0
    for line in lines[:8]:
        value = line.strip().lstrip("#").strip()
        words = re.findall(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ'-]+", value)
        if 2 <= len(words) <= 4 and " ".join(words) == value:
            if all(word[0].isupper() for word in words) and all(word.casefold() in hints for word in words):
                start = offset + line.find(value)
                spans.append(Span(start, start + len(value), "PERSON", 2))
        offset += len(line)
    return spans


def _reference_names(text: str) -> list[Span]:
    heading = re.search(r"(?im)^\s*(?:#{1,6}\s*)?(?:references|références)\s*:?\s*$", text)
    if not heading:
        return []
    spans = []
    pattern = re.compile(r"(?m)^\s*(?:[-*]\s*)?([A-ZÀ-Þ][a-zà-ÿ'-]+(?:\s+[A-ZÀ-Þ][a-zà-ÿ'-]+){1,3})")
    for match in pattern.finditer(text, heading.end()):
        spans.append(Span(match.start(1), match.end(1), "PERSON", 2))
    return spans


def _merge_spans(spans: list[Span], length: int) -> list[Span]:
    for span in spans:
        if (
            span.label not in _ALLOWED_LABELS
            or type(span.start) is not int
            or type(span.end) is not int
            or not 0 <= span.start < span.end <= length
        ):
            raise PrivacyError("PII detector returned invalid spans.")
    groups = []
    for span in sorted(spans, key=lambda item: (item.start, item.end)):
        if groups and span.start < groups[-1][1]:
            start, end, selected = groups[-1]
            chosen = min((selected, span), key=lambda item: (item.priority, -(item.end - item.start)))
            groups[-1] = (start, max(end, span.end), chosen)
        else:
            groups.append((span.start, span.end, span))
    return [Span(start, end, selected.label, selected.priority) for start, end, selected in groups]


class Tokenizer:
    def __init__(self, profile: dict | None = None):
        self.known: list[tuple[str, str]] = []
        self.mapping: dict[str, str] = {}
        self._tokens: dict[tuple[str, str], str] = {}
        self._nonce = uuid.uuid4().hex[:12].upper()
        if profile:
            for key, value in profile.items():
                label = _FIELD_LABELS.get(_key(str(key)))
                if label and isinstance(value, str) and value.strip():
                    self._add_known(value.strip(), label)
                    if label == "PERSON":
                        for part in re.findall(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ'-]+", value):
                            if len(part) >= 2:
                                self._add_known(part, label)

    def _add_known(self, value: str, label: str) -> None:
        if len(value) >= 2 and (value, label) not in self.known:
            self.known.append((value, label))

    async def mask(self, text: str, *, unstructured: bool = False) -> str:
        if _TOKEN_LIKE.search(text):
            raise PrivacyError("Input contains a reserved privacy placeholder.")
        spans = _code_spans(text, self.known)
        if unstructured:
            spans.extend(_header_names(text))
            spans.extend(_reference_names(text))
            mode = os.getenv("PII_DETECTOR", "gliner").strip().lower()
            if mode not in {"code", "gliner"}:
                raise PrivacyError("PII detector mode is invalid.")
            if mode == "gliner":
                spans.extend(await _gliner_spans(text))
            for span in spans:
                if span.label == "PERSON":
                    value = text[span.start:span.end]
                    self._add_known(value, span.label)
                    for part in re.findall(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ'-]+", value):
                        self._add_known(part, span.label)
            spans.extend(_code_spans(text, self.known))
        output = []
        last = 0
        for span in _merge_spans(spans, len(text)):
            value = text[span.start:span.end]
            key = (span.label, value)
            if key not in self._tokens:
                token = f"{{{{PII_{span.label}_{self._nonce}_{len(self.mapping) + 1}}}}}"
                self._tokens[key] = token
                self.mapping[token] = value
            output.extend((text[last:span.start], self._tokens[key]))
            last = span.end
        output.append(text[last:])
        return "".join(output)

    def restore(self, value):
        if isinstance(value, str):
            result = _TOKEN.sub(lambda match: self.mapping.get(match.group(), match.group()), value)
            return result, bool(_TOKEN_REMAINDER.search(result))
        if isinstance(value, list):
            restored = [self.restore(item) for item in value]
            return [item for item, _ in restored], any(warning for _, warning in restored)
        if isinstance(value, dict):
            restored = {}
            unresolved = False
            for key, item in value.items():
                restored_key, key_warning = self.restore(key)
                restored_item, item_warning = self.restore(item)
                if restored_key in restored:
                    raise PrivacyError("Restored privacy placeholders produced duplicate keys.")
                restored[restored_key] = restored_item
                unresolved = unresolved or key_warning or item_warning
            return restored, unresolved
        return value, False


async def _gliner_spans(text: str) -> list[Span]:
    url = os.getenv("PII_SERVICE_URL", "http://pii-service:8000").rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme != "http" or parsed.hostname not in {"pii-service", "localhost", "127.0.0.1", "::1"}:
        raise PrivacyError("PII service must use an allowed local address.")
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            response = await client.post(f"{url}/detect", json={"text": text})
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("spans"), list):
            raise ValueError("Invalid response")
        spans = [
            Span(item["start"], item["end"], item["label"], 3)
            for item in payload["spans"]
            if isinstance(item, dict)
        ]
        if len(spans) != len(payload["spans"]):
            raise ValueError("Invalid response")
        return _merge_spans(spans, len(text))
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise PrivacyError("Local PII detector is unavailable or returned invalid data.") from exc


async def tokenize_input(
    user: str, operation: str, identity: dict | None = None
) -> tuple[str, Tokenizer]:
    """identity holds known personal values to mask in structured input without sending them."""
    mode = os.getenv("PII_DETECTOR", "gliner").strip().lower()
    if mode not in {"code", "gliner"}:
        raise PrivacyError("PII detector mode is invalid.")
    if operation == "profile_builder":
        if user.lstrip().startswith("%PDF-") or "\x00" in user:
            raise PrivacyError("Profile input must be locally extracted text, not a raw document.")
        tokenizer = Tokenizer()
        return await tokenizer.mask(user, unstructured=True), tokenizer
    try:
        context = json.loads(user)
    except (json.JSONDecodeError, TypeError) as exc:
        raise PrivacyError("Structured privacy input must be valid JSON.") from exc
    if not isinstance(context, dict) or not isinstance(context.get("profile"), dict):
        raise PrivacyError("Structured privacy input must contain a profile.")
    tokenizer = Tokenizer({**context["profile"], **(identity or {})})
    style = context.get("style_reference")
    if style is not None and not isinstance(style, str):
        raise PrivacyError("Style reference must be locally extracted text.")
    masked_style = await tokenizer.mask(style, unstructured=True) if style else style

    async def visit(value):
        if isinstance(value, str):
            return await tokenizer.mask(value)
        if isinstance(value, list):
            return [await visit(item) for item in value]
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if _key(str(key)) in {"filename", "source"}:
                    continue
                masked_key = await tokenizer.mask(key)
                result[masked_key] = masked_style if key == "style_reference" else await visit(item)
            return result
        if value is None or isinstance(value, (int, float, bool)):
            return value
        raise PrivacyError("Structured privacy input contains an unsupported value.")

    return json.dumps(await visit(context), ensure_ascii=False), tokenizer
