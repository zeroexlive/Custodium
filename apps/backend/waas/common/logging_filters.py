"""Log redaction: credentials must never reach log sinks.

Best-effort scrubbing of ``key=value`` / ``key: value`` credential
patterns and bearer tokens. This is defence in depth — code must
still never log secrets deliberately.
"""
from __future__ import annotations

import logging
import re

_PATTERNS = [
    re.compile(r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key|authorization|"
               r"temporary_password|reset_token|activation_token|mfa_token)\b"
               r"(\s*[:=]\s*|\s+)(\S+)"),
    re.compile(r"(?i)\bBearer\s+\S+"),
]


def redact(text: str) -> str:
    text = _PATTERNS[0].sub(lambda m: f"{m.group(1)}=[redacted]", text)
    return _PATTERNS[1].sub("Bearer [redacted]", text)


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - never break logging
            return True
        redacted = redact(message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True
