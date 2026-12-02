"""Async Google Gemini REST client with RPM limiting, backoff, and RPD breaker."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiError(Exception):
    """Non-retryable or exhausted Gemini API error."""


class DailyQuotaExhaustedError(GeminiError):
    """Raised when Gemini daily free-tier RPD quota appears exhausted."""


class ModelNotFoundError(GeminiError):
    """Raised when the configured Gemini model ID returns HTTP 404."""


class AsyncRateLimiter:
    """Async sliding-window RPM rate limiter."""

    def __init__(self, rpm: int, window_seconds: float = 60.0) -> None:
        self._rpm = max(1, rpm)
        self._window = window_seconds
        self._timestamps: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        """Wait until a request slot is available inside the rolling window."""
        while True:
            async with self._lock:
                now = time.monotonic()
                while self._timestamps and (now - self._timestamps[0]) >= self._window:
                    self._timestamps.popleft()
                if len(self._timestamps) < self._rpm:
                    self._timestamps.append(now)
                    return
                wait_for = self._window - (now - self._timestamps[0]) + 0.05
            await asyncio.sleep(max(0.05, wait_for))


def _is_daily_quota_message(body_text: str) -> bool:
    lowered = body_text.lower()
    return any(
        marker in lowered
        for marker in (
            "per_day",
            "per day",
            "requestsperday",
            "daily",
            "rpd",
            "generate_content_free_tier_requests",
        )
    )


def _extract_retry_after(resp: httpx.Response, attempt: int) -> float:
    raw = resp.headers.get("Retry-After")
    if raw:
        try:
            return min(60.0, max(1.0, float(raw)))
        except ValueError:
            pass
    return float(min(30, 2 ** (attempt + 1)))


class GeminiClient:
    """Lightweight async httpx client for Google Gemini v1beta REST API."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        api_key: str,
        rpm_limit: int = 10,
        max_concurrency: int = 2,
    ) -> None:
        self._client = client
        self._api_key = api_key
        self._limiter = AsyncRateLimiter(rpm=rpm_limit)
        self._sem = asyncio.Semaphore(max(1, max_concurrency))

    async def generate(
        self,
        model: str,
        system_instruction: str,
        user_content: str,
        response_schema: dict[str, Any] | None = None,
        temperature: float = 0.2,
        disable_thinking: bool = False,
    ) -> str:
        """Send a generateContent request with bounded concurrency, RPM guard, and retries."""
        url = f"{_GEMINI_BASE_URL}/{model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self._api_key,
        }
        gen_config: dict[str, Any] = {"temperature": temperature}
        if disable_thinking:
            gen_config["thinkingConfig"] = {"thinkingLevel": "minimal"}
        if response_schema is not None:
            gen_config["responseMimeType"] = "application/json"
            gen_config["responseSchema"] = response_schema

        body = {
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "contents": [{"role": "user", "parts": [{"text": user_content}]}],
            "generationConfig": gen_config,
        }

        max_attempts = 4
        for attempt in range(max_attempts):
            try:
                async with self._sem:
                    await self._limiter.acquire()
                    resp = await self._client.post(url, headers=headers, json=body, timeout=60.0)
            except (httpx.TimeoutException, httpx.HTTPError) as exc:
                if attempt < max_attempts - 1:
                    delay = float(2 ** (attempt + 1))
                    logger.warning(
                        "Gemini %s on %s; retrying in %.1fs",
                        type(exc).__name__,
                        model,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                raise GeminiError(f"Gemini network error on {model}: {type(exc).__name__}") from exc

            if resp.status_code == 200:
                return self._parse_text_response(resp.json())

            body_text = resp.text[:600]
            if resp.status_code == 404:
                raise ModelNotFoundError(f"Gemini model '{model}' not found (HTTP 404): {body_text}")
            if resp.status_code == 429:
                if _is_daily_quota_message(body_text):
                    raise DailyQuotaExhaustedError("Gemini daily free-tier RPD quota exhausted.")
                if attempt == max_attempts - 1:
                    raise DailyQuotaExhaustedError(
                        "Gemini 429 rate-limit persisted across retries; halting triage batch cleanly."
                    )
                delay = _extract_retry_after(resp, attempt)
                logger.warning("Gemini 429 rate limit on %s; retrying in %.1fs", model, delay)
                await asyncio.sleep(delay)
                continue

            if resp.status_code in (500, 502, 503, 504) and attempt < max_attempts - 1:
                delay = float(2 ** (attempt + 1))
                logger.warning("Gemini %d transient error on %s; retrying in %.1fs", resp.status_code, model, delay)
                await asyncio.sleep(delay)
                continue

            raise GeminiError(f"Gemini API error HTTP {resp.status_code}: {body_text}")

        raise GeminiError("Gemini request failed after retries")

    @staticmethod
    def _parse_text_response(payload: dict[str, Any]) -> str:
        candidates = payload.get("candidates") or []
        if not candidates:
            raise GeminiError("Gemini response contained no candidates")
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        texts = [
            str(p.get("text") or "")
            for p in parts
            if isinstance(p, dict) and p.get("text") and not p.get("thought")
        ]
        combined = "\n".join(texts).strip()
        if not combined:
            raise GeminiError("Gemini response candidate contained empty text")
        return combined

    async def generate_json(
        self,
        model: str,
        system_instruction: str,
        user_content: str,
        response_schema: dict[str, Any],
    ) -> dict[str, Any]:
        """Request structured JSON output (fast non-thinking mode) and parse into a dict."""
        raw = await self.generate(
            model=model,
            system_instruction=system_instruction,
            user_content=user_content,
            response_schema=response_schema,
            temperature=0.1,
            disable_thinking=True,
        )
        return json.loads(raw)
