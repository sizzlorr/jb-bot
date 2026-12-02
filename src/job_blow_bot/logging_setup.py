"""Structured logging with automatic secret redaction across messages and tracebacks."""

from __future__ import annotations

import logging
import re
import sys
from typing import Iterable

_PATTERN_SCRUBS = (
    re.compile(r"postgres(?:ql)?://[^\s'\"]+", re.IGNORECASE),
    re.compile(r"\bbot\d+:[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"),
)


def scrub_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    """Scrub explicit secret strings and credential patterns from rendered text."""
    result = text
    for secret in secrets:
        if secret and len(secret) >= 6 and secret in result:
            result = result.replace(secret, "[REDACTED]")
    for pattern in _PATTERN_SCRUBS:
        result = pattern.sub("[REDACTED]", result)
    return result


class SecretRedactingFilter(logging.Filter):
    """Scrub raw secrets and credentialed URLs from log record messages and args."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = tuple(s for s in secrets if s and len(s) >= 6)

    def _scrub(self, text: str) -> str:
        return scrub_secrets(text, self._secrets)

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = self._scrub(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    self._scrub(a) if isinstance(a, str) else a for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: (self._scrub(v) if isinstance(v, str) else v)
                    for k, v in record.args.items()
                }
        return True


class SecretRedactingFormatter(logging.Formatter):
    """Formatter that scrubs the entire rendered log entry including tracebacks."""

    def __init__(
        self,
        fmt: str | None = None,
        datefmt: str | None = None,
        secrets: Iterable[str] = (),
    ) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt)
        self._secrets = tuple(s for s in secrets if s and len(s) >= 6)

    def format(self, record: logging.LogRecord) -> str:
        rendered = super().format(record)
        return scrub_secrets(rendered, self._secrets)


def setup_logging(level: str = "INFO", secrets: Iterable[str] = ()) -> None:
    """Configure concise stdout logging with secret redaction."""
    secret_list = tuple(s for s in secrets if s and len(s) >= 6)
    root = logging.getLogger()
    root.handlers.clear()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        SecretRedactingFormatter(
            fmt="%(asctime)s %(levelname)s [%(name)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
            secrets=secret_list,
        )
    )
    handler.addFilter(SecretRedactingFilter(secret_list))

    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
