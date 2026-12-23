"""Keys and passwords that happen to be on screen never leave it.

Everything Baton reads can end up in front of a model or in a log, and people do keep an API key in an
untitled note. So window titles and control names are cleaned as they are read, and every text that goes to a
model or a log file passes through `mask` once more on its way out. A picture can't be cleaned this way: `see`
shows what is there.
"""
from __future__ import annotations

import logging
import re

GONE = "[secret]"

_SHAPES = re.compile("|".join((
    r"\bsk-(?:ant|proj|live|test|or|svcacct|admin)[A-Za-z0-9_-]{4,}",                 # Anthropic, OpenAI, OpenRouter
    r"\bsk-[A-Za-z0-9]{12,}",
    r"\b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{6,}", r"\bwhsec_[A-Za-z0-9+/=]{8,}",     # Stripe
    r"\bgh[pousr]_[A-Za-z0-9]{8,}", r"\bgithub_pat_[A-Za-z0-9_]{8,}", r"\bglpat-[A-Za-z0-9_-]{8,}",
    r"\bxox[abeoprs]-[A-Za-z0-9-]{8,}", r"\bxapp-[A-Za-z0-9-]{8,}",                     # Slack
    r"\b(?:AKIA|ASIA)[0-9A-Z]{8,}", r"\bAIza[A-Za-z0-9_-]{12,}", r"\bya29\.[A-Za-z0-9_-]{12,}",
    r"\bhf_[A-Za-z0-9]{10,}", r"\bnpm_[A-Za-z0-9]{12,}", r"\bpypi-[A-Za-z0-9_-]{12,}", r"\bdop_v1_[a-f0-9]{12,}",
    r"\b(?:gsk|r8|tvly|xai|nvapi|pplx|fw|csk)[_-][A-Za-z0-9_-]{16,}", r"\bSG\.[A-Za-z0-9_-]{8,}\.?[A-Za-z0-9_-]*",
    r"\beyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+){0,2}",                                 # a sign-in token
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)",
    r"\bAGE-SECRET-KEY-[A-Z0-9]{8,}", r"\b\d{8,10}:AA[A-Za-z0-9_-]{25,}",
)))
# "password: hunter2", "api_key=...": the label stays, what follows goes. Only when it looks like a value.
_LABEL = re.compile(r"(?i)\b((?:api[ _-]?key|secret(?:[ _-]?key)?|access[ _-]?(?:key|token)|auth[ _-]?token|refresh[ _-]?token|bearer|client[ _-]?secret|"
                    r"pass(?:word|wd|phrase)|recovery[ _-]?(?:code|key)|private[ _-]?key|token)\s*(?:[:=]|\bis\b)\s*[\"']?)((?!\[secret\])[^\s\"',;&]{6,})")
_BEARER = re.compile(r"(?i)\b(bearer\s+)([A-Za-z0-9._~+/=-]{16,})")
_IN_URL = re.compile(r"(?i)([?&](?:[\w-]*(?:key|token|secret|sig|signature|code|auth|session|password|ticket)[\w-]*)=)([^&\s\"#]{6,})")
_USER_URL = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^/\s:@]+:)([^@\s/]{3,})(@)", re.I)
_BLOB = re.compile(r"(?<![\w/\\.+-])(?=[A-Za-z0-9_-]*[a-z])(?=[A-Za-z0-9_-]*[A-Z])(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{32,}(?![\w/\\.-])")
_WORTH = re.compile(r"[A-Za-z0-9_-]{12}|[:=]|\bis\b|://|BEGIN ", re.I)


def _blob(m: re.Match) -> str:
    """A long run of mixed letters and digits is a key, unless it is words joined by dashes or a plain id."""
    s = m[0]
    parts = re.split(r"[-_]", s)
    if len(parts) > 2 and max(map(len, parts)) < 20:
        return s
    flips = sum(1 for a, b in zip(s, s[1:]) if a.isdigit() != b.isdigit() or a.isupper() != b.isupper())
    return GONE if flips >= len(s) / 4 else s


def mask(text: str) -> str:
    if not text or len(text) < 8 or not _WORTH.search(text):
        return text
    text = _SHAPES.sub(GONE, text)
    text = _BEARER.sub(rf"\1{GONE}", text)
    text = _LABEL.sub(lambda m: m[0] if m[2].lower().rstrip(".") in ("required", "incorrect", "invalid", "expired", "missing", "correct", "hidden", "(hidden)", "changed", "protected", "optional", "manager")
                      else m[1] + GONE, text)
    text = _IN_URL.sub(rf"\1{GONE}", text)
    text = _USER_URL.sub(rf"\1{GONE}\3", text)
    return _BLOB.sub(_blob, text)


class LogMask(logging.Filter):
    """On the log's own handler, so no line from any part of Baton can carry a key to disk."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            said = record.getMessage()
            safe = mask(said)
            if safe != said:
                record.msg, record.args = safe, None
        except Exception:
            pass
        return True
