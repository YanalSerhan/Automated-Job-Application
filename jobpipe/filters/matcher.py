"""Term matching for the rule filters.

This module exists because naive keyword matching is quietly wrong on
exactly the terms this project needs. A plain substring search for the
language "C" matches "C++" and "C#". `\\bR\\b` matches the R in "R&D".
"Go" matches nothing useful if you allow substrings, because it appears
inside "Google" and "Mongo".

So the config files hold plain, readable keywords, and the awkward cases
are handled here where they can be tested.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

# Characters that may legitimately be part of a technology token, and which
# therefore must not be treated as a word boundary. "C" followed by "+" is
# not the language C.
_TOKEN_CHARS = r"A-Za-z0-9+#&._"

# Single letters are the dangerous case: a bare letter needs lookarounds on
# both sides that exclude every character a longer token could continue with.
_SINGLE_LETTER_RE = re.compile(r"^[A-Za-z]$")


def compile_term(term: str) -> re.Pattern[str]:
    """Compile one keyword into a pattern that will not over-match.

    Internal whitespace becomes flexible, so "tel aviv" matches
    "Tel  Aviv" and "Tel-Aviv".
    """
    cleaned = term.strip()
    if not cleaned:
        raise ValueError("cannot compile an empty term")

    if _SINGLE_LETTER_RE.match(cleaned):
        # "c" must not match c++, c#, or the C in "CTO"; "r" must not
        # match "R&D" or "React".
        return re.compile(
            rf"(?<![{_TOKEN_CHARS}]){re.escape(cleaned)}(?![{_TOKEN_CHARS}])",
            re.IGNORECASE,
        )

    parts = [re.escape(p) for p in cleaned.split()]
    body = r"[\s\-_/]+".join(parts)

    starts_wordish = bool(re.match(r"[A-Za-z0-9]", cleaned))
    ends_wordish = bool(re.search(r"[A-Za-z0-9]$", cleaned))

    # A term that begins or ends with punctuation (".net", "c++", "c#")
    # cannot use \b there, because \b is defined against word characters.
    #
    # A leading-punctuation term gets NO left guard on purpose: ".net" must
    # match "ASP.NET", which really is .NET. The right guard still prevents
    # matching inside a longer token such as "subnet.network".
    prefix = r"\b" if starts_wordish else ""
    suffix = r"\b" if ends_wordish else rf"(?![{_TOKEN_CHARS}])"
    return re.compile(prefix + body + suffix, re.IGNORECASE)


def compile_terms(terms: Iterable[str]) -> list[re.Pattern[str]]:
    return [compile_term(t) for t in terms if t and t.strip()]


def find_matches(
    text: str | None, patterns: Sequence[re.Pattern[str]], *, limit: int = 5
) -> list[str]:
    """Return the distinct matched substrings, preserving the text's casing."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for pattern in patterns:
        for match in pattern.finditer(text):
            value = match.group(0).strip()
            key = value.lower()
            if key and key not in seen:
                seen.add(key)
                found.append(value)
            if len(found) >= limit:
                return found
    return found


def matches_any(text: str | None, patterns: Sequence[re.Pattern[str]]) -> bool:
    if not text:
        return False
    return any(p.search(text) for p in patterns)
