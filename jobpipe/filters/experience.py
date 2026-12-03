"""Years-of-experience parsing for the D3 rule.

D3: parse the MINIMUM years a posting states. 0, 1 or 2 pass. 3 or more
rejects. An unparseable or absent statement passes through to the LLM gate
rather than being dropped, because rejecting on absent data is the
over-filtering failure this project cannot afford.

Taking the minimum is deliberate and lenient. A posting saying "3-5 years"
in one place and "2+ years with Python" in another reads as 2, passes, and
lets the fit scorer judge it. Being wrong in the direction of showing you
a posting costs a few seconds; being wrong the other way costs you a job
you never saw.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_YEARS_ALLOWED = 2.0

_WORD_NUMBERS: dict[str, float] = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}

_NUM = r"(?:\d{1,2}(?:\.\d)?)"
_WORDS = "|".join(_WORD_NUMBERS)
_YEARS = r"(?:years?|yrs?\.?|y)"
_MONTHS = r"(?:months?|mos?\.?)"

# Ordered: a range must be tried before a bare number, or "3-5 years"
# would read as 3 from the range pattern and also 5 from the bare one.
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # 3-5 years / 3 to 5 years / en-dash and em-dash ranges
    # \u2013 and \u2014 are the en and em dash: postings really do write "3\u20135 years".
    (
        re.compile(
            rf"({_NUM})\s*(?:-|--|to|through|[\u2013\u2014])\s*{_NUM}\s*\+?\s*{_YEARS}", re.I
        ),
        "range",
    ),
    # minimum 3 years / at least 2 years / no less than 2 years
    (
        re.compile(
            rf"(?:minimum|min\.?|at\s+least|no\s+less\s+than|over)\s+(?:of\s+)?({_NUM})\s*\+?\s*{_YEARS}",
            re.I,
        ),
        "minimum",
    ),
    # 2+ years / 2 + yrs
    (re.compile(rf"({_NUM})\s*\+\s*{_YEARS}", re.I), "plus"),
    # 24 months
    (re.compile(rf"({_NUM})\s*\+?\s*{_MONTHS}", re.I), "months"),
    # two years (spelled)
    (re.compile(rf"\b({_WORDS})\s*\+?\s*{_YEARS}", re.I), "spelled"),
    # 2 years (bare, last resort)
    (re.compile(rf"({_NUM})\s*{_YEARS}", re.I), "bare"),
)


@dataclass(frozen=True)
class YearsFinding:
    """What the parser saw. `matches` exists so --explain can show its work."""

    min_years: float | None
    matches: list[str] = field(default_factory=list)

    @property
    def parsed(self) -> bool:
        return self.min_years is not None

    @property
    def within_limit(self) -> bool:
        """True when the posting is in scope, INCLUDING when unparseable."""
        return self.min_years is None or self.min_years <= MAX_YEARS_ALLOWED


def _to_float(raw: str) -> float | None:
    key = raw.strip().lower()
    if key in _WORD_NUMBERS:
        return _WORD_NUMBERS[key]
    try:
        return float(key)
    except ValueError:
        return None


# "Founded 30 years ago", "a 12-year-old company": a duration, not a
# requirement. Taking the minimum protects against most stray numbers, but
# not against one that is the only number present.
_NOT_A_REQUIREMENT = re.compile(r"^\s*(?:ago|old\b)", re.I)


def parse_years(text: str | None) -> YearsFinding:
    """Find every stated experience quantity and return the smallest."""
    if not text:
        return YearsFinding(None, [])

    best: float | None = None
    seen: list[str] = []
    for pattern, kind in _PATTERNS:
        for match in pattern.finditer(text):
            value = _to_float(match.group(1))
            if value is None:
                continue
            if _NOT_A_REQUIREMENT.match(text[match.end() : match.end() + 8]):
                continue
            years = value / 12.0 if kind == "months" else value
            if years > 40:  # a date or a company age, not a requirement
                continue
            snippet = " ".join(match.group(0).split())
            if snippet not in seen:
                seen.append(snippet)
            if best is None or years < best:
                best = years
    return YearsFinding(best, seen[:8])
