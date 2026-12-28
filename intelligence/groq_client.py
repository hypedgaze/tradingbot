"""Centralized Groq language-model client for structured market intelligence."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from pydantic import BaseModel, Field, field_validator

logger = logging.getLogger(__name__) 


class GroqUsage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class GroqNewsExtraction(BaseModel):
    event_type: str
    affected_assets: list[str] = Field(default_factory=list)
    sentiment: str
    impact_level: str
    summary: str
    confidence: float
    is_new: bool = True
    market_already_expected: bool = False
    reasoning: str = ""

    @field_validator("sentiment")
    @classmethod
    def validate_sentiment(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in {"BULLISH", "BEARISH", "MIXED", "NEUTRAL"}:
            return "NEUTRAL"
        return normalized

    @field_validator("impact_level")
    @classmethod
    def validate_impact(cls, value: str) -> str:
        normalized = value.strip().upper()
        return normalized if normalized in {"LOW", "MEDIUM", "HIGH"} else "LOW"

    @field_validator("confidence")
    @classmethod
    def validate_confidence(cls, value: float) -> float:
        return min(1.0, max(0.0, float(value)))

    @field_validator("affected_assets")
    @classmethod
    def normalize_assets(cls, values: list[str]) -> list[str]:
        normalized = []
        for value in values:
            asset = str(value).strip().upper()
            if asset and asset not in normalized:
                normalized.append(asset)
        return normalized


class GroqMarketSummary(BaseModel):
    summary: str
    key_supporting_factors: list[str] = Field(default_factory=list)
    key_risk_factors: list[str] = Field(default_factory=list)
    uncertainty: str


class GroqSignalExplanation(BaseModel):
    headline: str
    explanation: str
    supporting_evidence: list[str] = Field(default_factory=list)
    contradictory_evidence: list[str] = Field(default_factory=list)
    uncertainty: str
    disclaimer: str = "Informational only; not a trade recommendation."


class GroqClient:
    """Retrying, rate-limited Groq client with Pydantic structured responses."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        *,
        timeout_seconds: float = 30.0,
        max_retries: int = 3,
        requests_per_minute: int = 30,
        input_cost_per_million: float = 0.0,
        output_cost_per_million: float = 0.0,
        usage_callback: Callable[[GroqUsage, float | None], None] | None = None,
    ) -> None:
        self.api_key = api_key or os.getenv("GROQ_API_KEY")
        self.model = model or os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.requests_per_minute = max(1, requests_per_minute)
        self.input_cost_per_million = input_cost_per_million
        self.output_cost_per_million = output_cost_per_million
        self.usage_callback = usage_callback
        self._lock = threading.Lock()
        self._request_times: list[float] = []

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _wait_for_rate_limit(self) -> None:
        with self._lock:
            now = time.monotonic()
            cutoff = now - 60.0
            self._request_times = [timestamp for timestamp in self._request_times if timestamp > cutoff]
            if len(self._request_times) >= self.requests_per_minute:
                wait_seconds = max(0.1, 60.0 - (now - self._request_times[0]))
            else:
                wait_seconds = 0.0
            if wait_seconds:
                time.sleep(wait_seconds)
            self._request_times.append(time.monotonic())

    def complete_structured(self, system_prompt: str, user_payload: dict[str, Any], response_model: type[BaseModel]) -> BaseModel | None:
        if not self.configured:
            return None

        payload = {
            "model": self.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
        }

        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                self._wait_for_rate_limit()
                request = urllib.request.Request(
                    "https://api.groq.com/openai/v1/chat/completions",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                    result = json.loads(response.read())

                content = result["choices"][0]["message"]["content"]
                parsed = response_model.model_validate_json(content)

                usage_raw = result.get("usage") or {}
                usage = GroqUsage(
                    prompt_tokens=int(usage_raw.get("prompt_tokens") or 0),
                    completion_tokens=int(usage_raw.get("completion_tokens") or 0),
                    total_tokens=int(usage_raw.get("total_tokens") or 0),
                )
                estimated_cost = None
                if usage.total_tokens:
                    estimated_cost = (
                        usage.prompt_tokens * self.input_cost_per_million / 1_000_000
                        + usage.completion_tokens * self.output_cost_per_million / 1_000_000
                    )
                if self.usage_callback:
                    self.usage_callback(usage, estimated_cost)
                return parsed

            except urllib.error.HTTPError as error:
                last_error = error
                if error.code == 429:
                    retry_after = error.headers.get("retry-after")
                    delay = float(retry_after) if retry_after else min(30.0, 2 ** attempt)
                elif 500 <= error.code < 600:
                    delay = min(30.0, 2 ** attempt)
                else:
                    logger.warning("Groq request rejected with HTTP %s.", error.code)
                    return None
                if attempt < self.max_retries:
                    time.sleep(delay)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, ValueError) as error:
                last_error = error
                if attempt < self.max_retries:
                    time.sleep(min(30.0, 2 ** attempt))

        logger.warning("Groq request failed after retries (%s).", type(last_error).__name__ if last_error else "unknown")
        return None

    def summarize_market(self, quantitative_snapshot: dict[str, Any]) -> GroqMarketSummary | None:
        system_prompt = (
            "You summarize verified market data. Never calculate or invent prices, indicators, "
            "option Greeks, entries, stop losses or targets. Use only the supplied JSON. "
            "Return key supporting factors, key risk factors and uncertainty."
        )
        result = self.complete_structured(system_prompt, quantitative_snapshot, GroqMarketSummary)
        return result if isinstance(result, GroqMarketSummary) else None

    def explain_signal(self, verified_signal: dict[str, Any]) -> GroqSignalExplanation | None:
        system_prompt = (
            "You explain a pre-calculated quantitative signal. Never change its direction, "
            "prices, stop loss, targets or risk/reward. Identify only supporting evidence, "
            "contradictory evidence and uncertainty in the supplied JSON."
        )
        result = self.complete_structured(system_prompt, verified_signal, GroqSignalExplanation)
        return result if isinstance(result, GroqSignalExplanation) else None
