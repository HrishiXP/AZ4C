"""Model access for the agents.

One place for retries, provider fallback, caching and the model-call log.
Keys are read from the four variables in .env.example and are never written
to a log or a trace.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config
from .tracing import TraceRecorder


def _safe_error(exc: Exception) -> str:
    message = str(exc)
    for settings in config.providers().values():
        if settings.api_key:
            message = message.replace(settings.api_key, "[redacted]")
    return re.sub(r"(?:gsk_|AIza)[A-Za-z0-9_-]+", "[redacted]", message)[:300]


class LLMError(RuntimeError):
    pass


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class LLMResponse:
    text: str
    provider: str
    model: str
    latency_ms: int
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cached: bool = False
    attempt: int = 1
    fallback_from: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class ModelCallLogger:
    """Append-only JSONL log of every model attempt."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (config.logs_dir() / "model_calls.jsonl")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def write(self, record: dict[str, Any]) -> None:
        record = {"ts": _utc_now(), **record}
        with self._lock, self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


class LLMClient:
    def __init__(
        self,
        *,
        role: str,
        run_id: str | None = None,
        trace: TraceRecorder | None = None,
        logger: ModelCallLogger | None = None,
    ) -> None:
        self.role = role
        self.run_id = run_id
        self.trace = trace
        self.logger = logger or ModelCallLogger()
        self.available = config.providers()
        self.model_config = config.resolve_role_model(role, self.available)
        self.is_mock = self.model_config.provider == "mock"
        self.timeout = config.llm_timeout()
        self.max_retries = config.llm_max_retries()
        self.cache_enabled = config.cache_enabled()
        self.cache_dir = config.cache_dir()
        self._client: Any = None

    # ------------------------------------------------------------------ cache
    def _cache_key(self, messages: list[dict[str, str]], response_format: dict[str, Any] | None) -> str:
        payload = json.dumps(
            {
                "provider": self.model_config.provider,
                "model": self.model_config.model,
                "messages": messages,
                "response_format": response_format,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return _sha(payload)

    def _cache_get(self, key: str) -> dict[str, Any] | None:
        if not self.cache_enabled:
            return None
        path = self.cache_dir / f"{key}.json"
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _cache_put(self, key: str, value: dict[str, Any]) -> None:
        if not self.cache_enabled:
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        (self.cache_dir / f"{key}.json").write_text(
            json.dumps(value, ensure_ascii=False), encoding="utf-8"
        )

    # ------------------------------------------------------------------- call
    def chat(
        self,
        *,
        agent: str,
        messages: list[dict[str, str]],
        response_format: dict[str, Any] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        if self.is_mock:
            raise LLMError("mock mode: the agent should use its deterministic path")
        prompt_hash = _sha(json.dumps(messages, ensure_ascii=False))
        key = self._cache_key(messages, response_format)
        cached = self._cache_get(key)
        if cached:
            response = LLMResponse(
                text=cached["text"],
                provider=self.model_config.provider,
                model=self.model_config.model,
                latency_ms=0,
                prompt_tokens=cached.get("prompt_tokens"),
                completion_tokens=cached.get("completion_tokens"),
                total_tokens=cached.get("total_tokens"),
                cached=True,
            )
            self._log(
                agent=agent,
                response=response,
                prompt_hash=prompt_hash,
                status="ok",
                attempt=1,
                cache_hit=True,
            )
            return response

        attempts: list[dict[str, Any]] = []
        providers_to_try = [self.model_config.provider]
        other = "gemini" if self.model_config.provider == "groq" else "groq"
        if self.available.get(other) and self.available[other].available:
            providers_to_try.append(other)

        last_error: Exception | None = None
        for provider_index, provider_name in enumerate(providers_to_try):
            if not self.available.get(provider_name) or not self.available[provider_name].available:
                continue
            model = self.model_config.model
            if provider_index > 0:
                defaults = config.DEFAULT_ORCHESTRATOR if self.role == "orchestrator" else config.DEFAULT_SPECIALIST
                model = defaults[provider_name]
            for attempt in range(1, self.max_retries + 1):
                started = time.perf_counter()
                try:
                    text, usage = self._one_call(
                        provider_name=provider_name,
                        model=model,
                        messages=messages,
                        response_format=response_format,
                        temperature=temperature,
                        max_tokens=max_tokens,
                    )
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    response = LLMResponse(
                        text=text,
                        provider=provider_name,
                        model=model,
                        latency_ms=latency_ms,
                        prompt_tokens=usage.get("prompt_tokens"),
                        completion_tokens=usage.get("completion_tokens"),
                        total_tokens=usage.get("total_tokens"),
                        attempt=attempt,
                        fallback_from=self.model_config.provider if provider_index > 0 else None,
                    )
                    self._log(
                        agent=agent,
                        response=response,
                        prompt_hash=prompt_hash,
                        status="ok",
                        attempt=attempt,
                        cache_hit=False,
                    )
                    self._cache_put(
                        key,
                        {
                            "text": text,
                            "prompt_tokens": response.prompt_tokens,
                            "completion_tokens": response.completion_tokens,
                            "total_tokens": response.total_tokens,
                        },
                    )
                    return response
                except Exception as exc:  # noqa: BLE001 - provider errors are values here
                    latency_ms = int((time.perf_counter() - started) * 1000)
                    last_error = exc
                    status = _status_of(exc)
                    attempts.append(
                        {
                            "provider": provider_name,
                            "model": model,
                            "attempt": attempt,
                            "status": status,
                            "latency_ms": latency_ms,
                            "error": f"{type(exc).__name__}: {_safe_error(exc)}",
                        }
                    )
                    self._log(
                        agent=agent,
                        response=LLMResponse(
                            text="",
                            provider=provider_name,
                            model=model,
                            latency_ms=latency_ms,
                            attempt=attempt,
                        ),
                        prompt_hash=prompt_hash,
                        status=status,
                        attempt=attempt,
                        cache_hit=False,
                        error=f"{type(exc).__name__}: {_safe_error(exc)}",
                    )
                    if not _retryable(exc) or attempt >= self.max_retries:
                        break
                    delay = re.search(r"try again in ([0-9.]+)s", str(exc))
                    time.sleep(min(60, float(delay[1]) + 1) if delay else _backoff(attempt))
        raise LLMError(
            f"All model attempts failed for {self.role}. "
            + json.dumps(attempts[-3:], ensure_ascii=False)
            + (f" Last error: {_safe_error(last_error)}" if last_error else "")
        )

    def _one_call(
        self,
        *,
        provider_name: str,
        model: str,
        messages: list[dict[str, str]],
        response_format: dict[str, Any] | None,
        temperature: float | None,
        max_tokens: int | None,
    ) -> tuple[str, dict[str, int | None]]:
        from openai import OpenAI

        settings = self.available[provider_name]
        # Retries are handled by LLMClient.chat so every attempt is logged.
        client = OpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url,
            timeout=self.timeout,
            max_retries=0,
        )
        # Groq prefers max_completion_tokens; Gemini accepts max_tokens. Either
        # can be swapped below if an OpenAI-compatible endpoint rejects it.
        token_limit = max_tokens or self.model_config.max_tokens
        token_key = "max_completion_tokens" if provider_name == "groq" else "max_tokens"
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": self.model_config.temperature if temperature is None else temperature,
        }
        if provider_name == "groq" and model.startswith("openai/gpt-oss-"):
            kwargs["reasoning_effort"] = "low"
        if token_limit:
            kwargs[token_key] = token_limit
        if response_format:
            kwargs["response_format"] = response_format
        completion = None
        for attempt in range(3):
            try:
                completion = client.chat.completions.create(**kwargs)
                break
            except Exception as exc:  # noqa: BLE001
                # Some OpenAI-compatible models reject JSON mode or one spelling
                # of the output-token limit. Drop/swap one rejected parameter at
                # a time; the prompt already asks for one JSON object.
                if not _is_bad_request(exc) or attempt == 2:
                    raise
                message = str(exc).lower()
                changed = False
                if "response_format" in kwargs and "response_format" in message:
                    kwargs.pop("response_format", None)
                    changed = True
                if "max_completion_tokens" in kwargs and "max_completion_tokens" in message:
                    kwargs["max_tokens"] = kwargs.pop("max_completion_tokens")
                    changed = True
                elif "max_tokens" in kwargs and "max_tokens" in message:
                    kwargs["max_completion_tokens"] = kwargs.pop("max_tokens")
                    changed = True
                if not changed and "response_format" in kwargs:
                    kwargs.pop("response_format", None)
                    changed = True
                if not changed:
                    raise
        if completion is None:  # pragma: no cover - defensive
            raise LLMError("Model call returned no completion")
        text = completion.choices[0].message.content or ""
        usage = getattr(completion, "usage", None)
        return text, {
            "prompt_tokens": getattr(usage, "prompt_tokens", None) if usage else None,
            "completion_tokens": getattr(usage, "completion_tokens", None) if usage else None,
            "total_tokens": getattr(usage, "total_tokens", None) if usage else None,
        }

    # ------------------------------------------------------------------- logs
    def _log(
        self,
        *,
        agent: str,
        response: LLMResponse,
        prompt_hash: str,
        status: str,
        attempt: int,
        cache_hit: bool,
        error: str | None = None,
    ) -> None:
        record = {
            "run_id": self.run_id,
            "role": self.role,
            "agent": agent,
            "provider": response.provider,
            "model": response.model,
            "status": status,
            "attempt": attempt,
            "cache_hit": cache_hit,
            "latency_ms": response.latency_ms,
            "prompt_tokens": response.prompt_tokens,
            "completion_tokens": response.completion_tokens,
            "total_tokens": response.total_tokens,
            "prompt_sha256": prompt_hash,
            "response_sha256": _sha(response.text) if response.text else None,
            "fallback_from": response.fallback_from,
            "error": error,
            "cost_usd": 0.0,
            "pricing_note": "Groq/Gemini free tier; see README for paid-equivalent assumptions",
        }
        self.logger.write(record)
        if self.trace:
            self.trace.add(
                "llm_call",
                agent=agent,
                provider=response.provider,
                model=response.model,
                status=status,
                attempt=attempt,
                cache_hit=cache_hit,
                latency_ms=response.latency_ms,
                prompt_tokens=response.prompt_tokens,
                completion_tokens=response.completion_tokens,
                fallback_from=response.fallback_from,
                error=error,
            )

    def log_mock_call(self, *, agent: str, prompt: str, output: str, latency_ms: int = 0) -> None:
        record = {
            "run_id": self.run_id,
            "role": self.role,
            "agent": agent,
            "provider": "mock",
            "model": "deterministic-offline",
            "status": "mock",
            "attempt": 1,
            "cache_hit": False,
            "latency_ms": latency_ms,
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
            "prompt_sha256": _sha(prompt),
            "response_sha256": _sha(output),
            "fallback_from": None,
            "error": None,
            "cost_usd": 0.0,
            "pricing_note": "offline deterministic mode",
        }
        self.logger.write(record)
        if self.trace:
            self.trace.add(
                "llm_call",
                agent=agent,
                provider="mock",
                model="deterministic-offline",
                status="mock",
                attempt=1,
                cache_hit=False,
                latency_ms=latency_ms,
                prompt_tokens=None,
                completion_tokens=None,
                fallback_from=None,
                error=None,
            )


def _status_of(exc: Exception) -> str:
    code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    return f"http_{code}" if code else type(exc).__name__


def _is_bad_request(exc: Exception) -> bool:
    code = getattr(exc, "status_code", None)
    return code in {400, 404, 422}


def _retryable(exc: Exception) -> bool:
    code = getattr(exc, "status_code", None)
    if code in {408, 409, 429, 500, 502, 503, 504}:
        return True
    text = str(exc).lower()
    return any(token in text for token in ("rate limit", "timeout", "temporarily", "overloaded", "connection"))


def _backoff(attempt: int) -> float:
    base = min(30.0, 2.0 ** attempt)
    return base + random.uniform(0, 0.75)
