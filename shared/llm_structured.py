"""
Provider abstraction for structured LLM calls.

Every pipeline module needs the same thing: turn (system prompt, user content, an expected
Pydantic schema) into a validated instance of that schema. Before this change that need was met
by calling OpenAI's Chat Completions API directly from every call site's import of
`call_openai_structured` — correct behavior, but it meant "swap providers" would have meant
touching profile_builder.py, cv_tailoring.py, llm_matching.py, and job_service.py all at once.

Now there's one interface (StructuredLLMProvider) and one implementation (OpenAIProvider). Adding
a second provider is: write a new subclass, register it in _PROVIDERS, and point LLM_PROVIDER at
it — no pipeline module changes.

Note: OpenAI's strict json_schema mode has specific constraints (every property listed in
"required", nested objects need additionalProperties:false). Pydantic v2 models with
extra="forbid" satisfy this, but double-check with a real call before relying on it in production —
strict-mode compatibility has changed across API versions.
"""

import logging
import os
import time
from abc import ABC, abstractmethod
from contextvars import ContextVar
from typing import Type, TypeVar

from openai import AsyncOpenAI, OpenAIError
from pydantic import BaseModel, ValidationError

from shared.config import OPENAI_MODELS, OPENAI_REASONING_EFFORT, OPENAI_TIMEOUT_SECONDS
from shared.pii import PrivacyError, tokenize_input

T = TypeVar("T", bound=BaseModel)
logger = logging.getLogger("tip-api")
_SENSITIVE_OPERATIONS = {"profile_builder", "job_matching", "cv_tailoring", "cover_letter_tailoring"}
_PRIVACY_WARNINGS: ContextVar[list[str] | None] = ContextVar("privacy_warnings", default=None)
_TOKEN_WARNING = "Some privacy placeholders could not be restored; review the result."
_TOKEN_INSTRUCTIONS = (
    "\nPrivacy placeholders beginning with PII_ represent source values. Copy each placeholder exactly "
    "when referring to that value; do not alter, invent, translate, or expand placeholders."
)


class SanitizedInput(str):
    """Marks input that passed the local privacy boundary."""


def begin_privacy_warnings():
    return _PRIVACY_WARNINGS.set([])


def privacy_warning() -> str | None:
    warnings = _PRIVACY_WARNINGS.get()
    return "; ".join(dict.fromkeys(warnings)) if warnings else None


def end_privacy_warnings(token) -> None:
    _PRIVACY_WARNINGS.reset(token)


def token_usage(usage) -> dict[str, int | None]:
    """Token counts only (never content), read defensively from a Responses API usage object."""

    def count(value) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    input_details = getattr(usage, "input_tokens_details", None)
    output_details = getattr(usage, "output_tokens_details", None)
    return {
        "input_tokens": count(getattr(usage, "input_tokens", None)),
        "cached_tokens": count(getattr(input_details, "cached_tokens", None)),
        "output_tokens": count(getattr(usage, "output_tokens", None)),
        "reasoning_tokens": count(getattr(output_details, "reasoning_tokens", None)),
    }


class StructuredProviderError(Exception):
    """Safe failure raised when structured model processing cannot complete."""


class StructuredLLMProvider(ABC):
    """
    Interface every LLM provider implements. Callers depend on this, never on a vendor SDK or
    a specific HTTP API shape — that's what makes the provider swappable.
    """

    @abstractmethod
    async def complete(
        self, system: str, user: str, schema_model: Type[T], *, operation: str, model: str | None = None
    ) -> T:
        """Return a validated `schema_model` instance, or raise StructuredProviderError."""
        raise NotImplementedError


class OpenAIProvider(StructuredLLMProvider):
    """Calls OpenAI's Responses API for typed structured output."""

    def __init__(self, models: dict[str, str] | None = None, timeout_seconds: float | None = None):
        self._models = OPENAI_MODELS if models is None else models
        self._timeout_seconds = OPENAI_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds

    def _model_for(self, operation: str, model: str | None) -> str:
        selected = model or self._models.get(operation)
        if not selected:
            raise StructuredProviderError("External processing is not configured.")
        return selected

    async def complete(
        self, system: str, user: str, schema_model: Type[T], *, operation: str, model: str | None = None
    ) -> T:
        if operation in _SENSITIVE_OPERATIONS and not isinstance(user, SanitizedInput):
            raise StructuredProviderError("Sensitive input has not passed the privacy boundary.")
        started_at = time.perf_counter()
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            logger.error("Structured provider is not configured (operation=%s, reason=missing_api_key)", operation)
            raise StructuredProviderError("External processing is not configured.")
        try:
            selected_model = self._model_for(operation, model)
        except StructuredProviderError:
            logger.error("Structured provider is not configured (operation=%s, reason=missing_model)", operation)
            raise
        try:
            async with AsyncOpenAI(api_key=api_key, timeout=self._timeout_seconds) as client:
                response = await client.responses.parse(
                    model=selected_model,
                    instructions=system,
                    input=user,
                    text_format=schema_model,
                    reasoning={"effort": OPENAI_REASONING_EFFORT},
                    store=False,
                )
            if response.output_parsed is None:
                raise StructuredProviderError("External processing did not return a usable result.")
            result = response.output_parsed
            duration_ms = int((time.perf_counter() - started_at) * 1000)
            usage = token_usage(getattr(response, "usage", None))
            logger.info(
                "Structured provider completed (operation=%s, model=%s, duration_ms=%s, input_tokens=%s, "
                "cached_tokens=%s, output_tokens=%s, reasoning_tokens=%s)",
                operation,
                selected_model,
                duration_ms,
                usage["input_tokens"],
                usage["cached_tokens"],
                usage["output_tokens"],
                usage["reasoning_tokens"],
                extra={"operation": operation, "model": selected_model, "duration_ms": duration_ms, **usage},
            )
            return result
        except StructuredProviderError as exc:
            logger.warning(
                "Structured provider failed (operation=%s, model=%s, error_type=%s): %s",
                operation,
                selected_model,
                type(exc).__name__,
                exc,
                extra={
                    "operation": operation,
                    "model": selected_model,
                    "duration_ms": int((time.perf_counter() - started_at) * 1000),
                },
            )
            raise
        except (OpenAIError, KeyError, TypeError, ValueError) as exc:
            error_metadata = {
                "operation": operation,
                "model": selected_model,
                "duration_ms": int((time.perf_counter() - started_at) * 1000),
                "error_type": type(exc).__name__,
            }
            for attribute in ("status_code", "request_id", "code", "param", "type"):
                value = getattr(exc, attribute, None)
                if isinstance(value, (int, str)):
                    error_metadata[f"openai_{attribute}"] = value
            visible_details = ", ".join(
                f"{key}={error_metadata[key]}"
                for key in (
                    "error_type",
                    "model",
                    "openai_status_code",
                    "openai_code",
                    "openai_type",
                    "openai_param",
                    "openai_request_id",
                )
                if key in error_metadata
            )
            logger.warning(
                "Structured provider failed (%s)",
                visible_details,
                extra=error_metadata,
            )
            raise StructuredProviderError("External processing failed.") from exc


_PROVIDERS: dict[str, Type[StructuredLLMProvider]] = {
    "openai": OpenAIProvider,
}

_active_provider: StructuredLLMProvider | None = None


def get_llm_provider() -> StructuredLLMProvider:
    """
    Returns the process-wide provider, selected once via the LLM_PROVIDER env var (default
    "openai") and cached. To add a real second provider: implement StructuredLLMProvider,
    add it to _PROVIDERS, set LLM_PROVIDER — nothing else in the app changes.
    """
    global _active_provider
    if _active_provider is None:
        provider_name = os.environ.get("LLM_PROVIDER", "openai")
        provider_cls = _PROVIDERS.get(provider_name)
        if provider_cls is None:
            raise StructuredProviderError(f"Unknown LLM_PROVIDER '{provider_name}'.")
        _active_provider = provider_cls()
    return _active_provider


def set_llm_provider(provider: StructuredLLMProvider | None) -> None:
    """
    Override (or reset, with None) the active provider. Intended for tests — inject a fake
    StructuredLLMProvider instead of monkeypatching HTTP calls or env vars.
    """
    global _active_provider
    _active_provider = provider


async def call_openai_structured(
    system: str,
    user: str,
    schema_model: Type[T],
    *,
    operation: str,
    model: str | None = None,
    identity: dict | None = None,
) -> T:
    """
    Stable entry point already imported by every pipeline module. Despite the name — kept as-is
    for now so this change doesn't also have to touch five call sites — this delegates to
    whichever provider `get_llm_provider()` resolves, not to OpenAI specifically. A follow-up
    pass can rename this to `call_structured_llm()` across the codebase once a second provider
    actually exists and the name stops matching reality.
    """
    if operation not in _SENSITIVE_OPERATIONS:
        if operation != "job_normalizer":
            raise StructuredProviderError("External processing operation is not registered.")
        return await get_llm_provider().complete(system, user, schema_model, operation=operation, model=model)
    if not isinstance(user, str) or not isinstance(system, str):
        raise StructuredProviderError("Sensitive input must be locally extracted text.")
    try:
        sanitized, tokenizer = await tokenize_input(user, operation, identity)
        sanitized_system = await tokenizer.mask(system)
        result = await get_llm_provider().complete(
            sanitized_system + _TOKEN_INSTRUCTIONS,
            SanitizedInput(sanitized),
            schema_model,
            operation=operation,
            model=model,
        )
        restored, unresolved = tokenizer.restore(result.model_dump())
        output = schema_model.model_validate(restored)
        if unresolved:
            warnings = _PRIVACY_WARNINGS.get()
            logger.warning("Structured provider returned unresolved privacy placeholders (operation=%s)", operation)
            if warnings is None:
                raise StructuredProviderError("External processing returned unresolved privacy placeholders.")
            warnings.append(_TOKEN_WARNING)
        return output
    except PrivacyError as exc:
        raise StructuredProviderError(str(exc)) from exc
    except ValidationError as exc:
        raise StructuredProviderError("External processing returned an invalid restored result.") from exc
