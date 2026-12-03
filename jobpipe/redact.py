"""Redaction of personal data and secrets from any string bound for a log.

Design note, deliberate: this module contains NO personal data. The phone
number and email address in cv.md must never appear in source, because
source is committed. Generic patterns catch the shapes; exact literals are
supplied at runtime from JOBPIPE_REDACT_EXTRA, which lives only in .env.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]{2,}")

# Structured digit runs that look like a phone number. Deliberately requires
# separators or a country prefix, then a digit-count gate below, so that
# timestamps, counts and durations in logs survive.
PHONE_CANDIDATE_RE = re.compile(
    r"\(?\+?\d{1,4}\)?[\s.\-]?\(?\d{2,4}\)?[\s.\-]?\d{3,4}[\s.\-]?\d{2,4}(?:[\s.\-]?\d{2,4})?"
)
PHONE_MIN_DIGITS = 9
PHONE_MAX_DIGITS = 15

SECRET_RE = re.compile(
    r"""(?xi)
    \b sk-[A-Za-z0-9_\-]{12,}            \b   # Anthropic / OpenAI style keys
  | \b ghp_[A-Za-z0-9]{20,}              \b   # GitHub tokens
  | \b xox[baprs]-[A-Za-z0-9\-]{10,}     \b   # Slack tokens
  | (?<=Bearer\ )[A-Za-z0-9._\-]{16,}         # bearer values
  | (?<=Basic\ )[A-Za-z0-9+/=]{16,}           # basic-auth values
    """
)

# user:password@host in a URL
URL_CREDENTIALS_RE = re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)")

EMAIL_MASK = "[email redacted]"
PHONE_MASK = "[phone redacted]"
SECRET_MASK = "[secret redacted]"
LITERAL_MASK = "[redacted]"
URL_CREDENTIALS_MASK = "[credentials redacted]"


SEPARATORS = " .-"


def _looks_like_phone(candidate: str) -> bool:
    """Digit-count plus shape gate.

    The digit count alone is not enough: a salary range such as
    ``25000-32000`` has ten digits and would be masked, destroying a field
    the pipeline legitimately logs. A real phone number carries additional
    structure -- a country prefix, parentheses, or at least two separators --
    or is a local number beginning with a trunk zero.
    """
    digits = sum(c.isdigit() for c in candidate)
    if not PHONE_MIN_DIGITS <= digits <= PHONE_MAX_DIGITS:
        return False
    separators = sum(1 for c in candidate if c in SEPARATORS)
    has_country_prefix = candidate.startswith("+")
    has_parens = "(" in candidate
    has_trunk_zero = candidate.lstrip("+").startswith("0")
    return has_country_prefix or has_parens or separators >= 2 or has_trunk_zero


def _mask_phones(text: str) -> str:
    def repl(m: re.Match[str]) -> str:
        return PHONE_MASK if _looks_like_phone(m.group(0)) else m.group(0)

    return PHONE_CANDIDATE_RE.sub(repl, text)


def _compile_literals(literals: Iterable[str]) -> list[re.Pattern[str]]:
    out: list[re.Pattern[str]] = []
    for raw in literals:
        value = raw.strip()
        if len(value) < 3:
            # Too short to redact safely: would shred unrelated log text.
            continue
        out.append(re.compile(re.escape(value), re.IGNORECASE))
    return out


class Redactor:
    """Scrubs emails, phone numbers, secrets and caller-supplied literals."""

    def __init__(self, extra_literals: Sequence[str] = ()) -> None:
        self._literals = _compile_literals(extra_literals)

    def __call__(self, text: str) -> str:
        return self.redact(text)

    def redact(self, text: str) -> str:
        if not text:
            return text
        out = URL_CREDENTIALS_RE.sub(URL_CREDENTIALS_MASK, text)
        out = SECRET_RE.sub(SECRET_MASK, out)
        out = EMAIL_RE.sub(EMAIL_MASK, out)
        out = _mask_phones(out)
        for pattern in self._literals:
            out = pattern.sub(LITERAL_MASK, out)
        return out


def parse_extra_literals(value: str | None) -> list[str]:
    """Parse JOBPIPE_REDACT_EXTRA: comma-separated literal strings."""
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]
