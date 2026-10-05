"""Redaction of secrets from anything headed to a log line or an event record.

Three independent nets, applied together:

1. **Key-based** — a mapping key that looks sensitive (``api_key``, ``Authorization``,
   ``refresh_token`` ...) has its value replaced, whatever the value is.
2. **Registered values** — every secret actually handed out by ``ScopedCredentials`` is
   registered here, and any occurrence of it inside any string is masked.
3. **Pattern-based** — well-known credential shapes (bearer tokens, ``sk-...`` keys, JWTs,
   sensitive URL query parameters, ``password=...`` fragments) are masked in free text.

Over-redaction costs a confusing log line; under-redaction leaks a credential that then
has to be rotated. The trade is made knowingly in favour of over-redaction.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Mapping
from datetime import date, datetime
from enum import Enum
from typing import Any, Final

from pydantic import SecretBytes, SecretStr

REDACTED: Final = "***REDACTED***"


#: Mapping keys whose values are always redacted. Substring match, case-insensitive.
#: ``token`` deliberately does not match ``tokens``/``token_count`` so LLM usage counts survive.
def _word(term: str) -> str:
    """`term` not embedded in a longer alphabetic word (underscores and digits are boundaries)."""
    return rf"(?<![a-z]){term}(?![a-z])"


SENSITIVE_KEY: Final = re.compile(
    "|".join(
        (
            r"pass(word|wd|phrase)",
            _word("pass"),
            r"secret",
            _word("token"),  # not `tokens`, so LLM usage counts survive
            r"api[_-]?key|apikey",
            _word(r"app[_-]?(key|id)"),
            r"credential",
            r"private[_-]?key",
            r"authori[sz]ation",
            _word("auth"),
            r"cookie",
            _word(r"session([_-]?(id|key))?"),
            r"access[_-]?key",
            r"signature",
            _word("sig"),
            _word("otp"),
            _word(r"mfa([_-]?code)?"),
        )
    ),
    re.IGNORECASE,
)

_VALUE_PATTERNS: Final = (
    # Authorization: Bearer <token> / Basic <b64>
    re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"),
    # Provider-style API keys: sk-..., sk-ant-..., ghp_..., github_pat_...
    re.compile(
        r"\b(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"
    ),
    # JWTs
    re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}"),
)

#: ``?app_key=...`` / ``&token=...`` inside URLs and query strings.
_QUERY_PARAM: Final = re.compile(
    r"(?i)([?&;][^=&#\s]*(?:key|token|secret|password|passwd|app_id|sig|signature|auth|session)"
    r"[^=&#\s]*=)[^&#\s]+"
)

#: ``password=hunter2`` / ``api_key: abc`` in free text.
_INLINE_ASSIGNMENT: Final = re.compile(
    r"(?i)\b((?:password|passwd|secret|api[_-]?key|app[_-]?key|access[_-]?token|refresh[_-]?token"
    r"|client[_-]?secret|token)\s*[:=]\s*)[\"']?[^\s\"',;&]+"
)

_MIN_REGISTERED_LEN: Final = 4
_SAFE_SCALARS: Final = (bool, int, float, type(None), datetime, date)


class Redactor:
    """Thread-safe redactor. One process-wide instance lives at ``REDACTOR``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._registered: frozenset[str] = frozenset()

    def register_secret(self, value: str) -> None:
        """Mask this exact value wherever it appears from now on."""
        if len(value) < _MIN_REGISTERED_LEN:
            # Masking 1-3 character strings would shred ordinary text; such values are
            # not credentials anyone should be using.
            return
        with self._lock:
            self._registered = self._registered | {value}

    def is_sensitive_key(self, key: str) -> bool:
        return bool(SENSITIVE_KEY.search(key))

    def redact_text(self, text: str) -> str:
        # Longest first, so a secret that contains another registered secret is fully masked.
        for secret in sorted(self._registered, key=len, reverse=True):
            if secret in text:
                text = text.replace(secret, REDACTED)
        for pattern in _VALUE_PATTERNS:
            text = pattern.sub(REDACTED, text)
        text = _QUERY_PARAM.sub(lambda m: m.group(1) + REDACTED, text)
        return _INLINE_ASSIGNMENT.sub(lambda m: m.group(1) + REDACTED, text)

    def redact(self, value: Any) -> Any:
        """Return a redacted copy of `value`. Never mutates the input."""
        return self._redact(value, depth=0)

    def _redact(self, value: Any, depth: int) -> Any:
        if depth > 32:
            return REDACTED
        if isinstance(value, (SecretStr, SecretBytes)):
            return REDACTED
        if isinstance(value, Enum):
            return value.value if isinstance(value.value, (str, int)) else str(value)
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, bytes):
            return REDACTED
        if isinstance(value, _SAFE_SCALARS):
            return value
        if isinstance(value, Mapping):
            out: dict[Any, Any] = {}
            for key, item in value.items():
                if isinstance(key, str) and self.is_sensitive_key(key):
                    out[key] = REDACTED
                else:
                    out[key] = self._redact(item, depth + 1)
            return out
        if isinstance(value, (list, tuple, set, frozenset)):
            items = [self._redact(item, depth + 1) for item in value]
            return items if not isinstance(value, tuple) else tuple(items)
        # Unknown objects: render, then scrub the rendering.
        return self.redact_text(repr(value))


REDACTOR: Final = Redactor()
