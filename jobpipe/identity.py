"""Identity keys for postings. Getting these wrong corrupts everything downstream.

Three distinct keys, for three distinct jobs:

``posting_id``   ``{source}:{native_id}`` -- stable across re-runs so a
                 re-fetch updates a row instead of inserting a new one.

``dedupe_key``   company + title -- catches the SAME job arriving from two
                 different sources (a company's own Greenhouse board and an
                 aggregator). Postings sharing a dedupe_key are scored once.

``raw_hash``     the payload's content -- tells a re-fetch that returned an
                 unchanged posting apart from one that was genuinely edited,
                 so the LLM scorer is not paid for twice.

``company_key``  normalized employer identity -- the duplicate-application
                 guard keys on this, so it has to collapse variants.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# Legal forms only. Deliberately excludes descriptive words such as
# "Technologies", "Systems" or "Software": stripping those would merge
# genuinely different employers ("Apex Systems" and "Apex Software").
LEGAL_SUFFIXES = frozenset(
    {
        "inc",
        "incorporated",
        "llc",
        "llp",
        "lp",
        "ltd",
        "ltda",
        "limited",
        "corp",
        "corporation",
        "co",
        "company",
        "plc",
        "gmbh",
        "mbh",
        "ag",
        "nv",
        "bv",
        "sa",
        "sas",
        "sarl",
        "srl",
        "spa",
        "oy",
        "oyj",
        "ab",
        "as",
        "asa",
        "aps",
        "pty",
        "pte",
        "kk",
        "pvt",
        "ug",
        "kg",
        "se",
    }
)

# Trailing geographic / org-unit qualifiers. "Acme Israel" is Acme.
GEO_SUFFIXES = frozenset(
    {
        "israel",
        "il",
        "usa",
        "us",
        "uk",
        "emea",
        "apac",
        "eu",
        "europe",
        "germany",
        "india",
        "canada",
        "france",
        "japan",
        "china",
        "global",
        "international",
        "worldwide",
        "rnd",
        "randd",
    }
)

# A suffix is NOT stripped when what remains ends in one of these, because
# the suffix is part of the name: "Bank of Israel" must not become "bank of".
DANGLING_TOKENS = frozenset(
    {"of", "for", "the", "and", "de", "del", "la", "le", "von", "van", "at", "in", "on"}
)

_PUNCT_RE = re.compile(r"[^a-z0-9]+")
_WS_RE = re.compile(r"\s+")


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _tokenize(text: str) -> list[str]:
    cleaned = _PUNCT_RE.sub(" ", text)
    return [t for t in _WS_RE.split(cleaned) if t]


def _strip_trailing(tokens: list[str], suffixes: frozenset[str]) -> list[str]:
    """Remove trailing suffix tokens, refusing to leave a dangling word."""
    out = list(tokens)
    while len(out) > 1 and out[-1] in suffixes:
        candidate = out[:-1]
        if candidate[-1] in DANGLING_TOKENS:
            break
        out = candidate
    return out


def normalize_company_name(name: str) -> str:
    """Auto-normalize an employer name to a comparison key (no alias lookup)."""
    base = _strip_accents(name).lower().replace("&", " and ")
    tokens = _tokenize(base)
    if not tokens:
        return ""
    tokens = _strip_trailing(tokens, LEGAL_SUFFIXES)
    tokens = _strip_trailing(tokens, GEO_SUFFIXES)
    tokens = _strip_trailing(tokens, LEGAL_SUFFIXES)
    return "".join(tokens)


def company_key(name: str, aliases: Mapping[str, str] | None = None) -> str:
    """Canonical employer key, alias table applied.

    Aliases are looked up against the raw lowercased name first, then the
    auto-normalized form, so either spelling can be mapped in config.
    """
    if not name or not name.strip():
        raise ValueError("company name is empty; cannot build a company_key")
    table = {k.strip().lower(): v for k, v in (aliases or {}).items()}
    raw_lower = _WS_RE.sub(" ", name.strip().lower())
    if raw_lower in table:
        return table[raw_lower]
    normalized = normalize_company_name(name)
    if normalized in table:
        return table[normalized]
    if not normalized:
        raise ValueError(f"company name {name!r} normalized to empty")
    return normalized


def load_company_aliases(path: str | Path) -> dict[str, str]:
    """Read config/company_aliases.json. A missing file is not an error."""
    p = Path(path)
    if not p.is_file():
        return {}
    data: Any = json.loads(p.read_text(encoding="utf-8"))
    aliases = data.get("aliases", {}) if isinstance(data, dict) else {}
    if not isinstance(aliases, dict):
        raise ValueError(f"{p}: 'aliases' must be an object")
    return {str(k): str(v) for k, v in aliases.items()}


# Coarse location buckets for the dedupe key.
#
# These tokens are deliberately duplicated here rather than read from
# config/filters.json, and the list is deliberately short. An identity key
# must be stable: if dedupe_key depended on mutable config, editing a
# keyword list would silently re-key every posting in the database and
# break every stored decision that referenced the old key.
BUCKET_ISRAEL = "il"
BUCKET_REMOTE = "remote"
BUCKET_OTHER = "other"
BUCKET_UNKNOWN = "unknown"

_ISRAEL_TOKENS = frozenset(
    {
        "israel",
        "tel aviv",
        "telaviv",
        "jerusalem",
        "haifa",
        "herzliya",
        "ramat gan",
        "netanya",
        "petah tikva",
        "raanana",
        "rehovot",
        "yokneam",
        "beer sheva",
        "beersheba",
        "modiin",
        "hod hasharon",
        "kfar saba",
        "caesarea",
        "holon",
        "givatayim",
        "rishon lezion",
    }
)
_REMOTE_TOKENS = frozenset({"remote", "work from home", "wfh", "anywhere", "telecommute"})


def location_bucket(location: str | None) -> str:
    """Classify a location coarsely, for the dedupe key only.

    Three buckets rather than none, because without this a role titled
    "Software Engineer" in Tel Aviv and the same title at the same company
    in Austin collapse into one job, and which one survives canonical
    selection is decided by lexical id order. That silently discards the
    one you could actually take.

    Splitting too eagerly is cheap: two rows for one job costs a second
    fit score, and the duplicate-application guard in stage 8 keys on
    company_key, so it still prevents applying twice. Merging too eagerly
    costs a job you never see. So this errs toward splitting.
    """
    if not location or not location.strip():
        return BUCKET_UNKNOWN
    # Drop apostrophes before tokenizing, or Hebrew transliterations split:
    # "Be'er Sheva" would become "be er sheva" and miss "beer sheva", and
    # the same for "Ra'anana" and "Modi'in".
    cleaned = _strip_accents(location).lower().replace("'", "").replace("\u2019", "")
    haystack = " ".join(_tokenize(cleaned))
    if any(token in haystack for token in _ISRAEL_TOKENS):
        return BUCKET_ISRAEL
    if any(token in haystack for token in _REMOTE_TOKENS):
        return BUCKET_REMOTE
    return BUCKET_OTHER


def normalize_title(title: str) -> str:
    """Normalize a job title for dedupe comparison.

    Parenthetical content is KEPT: 'Engineer (Backend)' and
    'Engineer (Frontend)' are different jobs and must not collapse.
    """
    base = _strip_accents(title).lower()
    tokens = _tokenize(base)
    return " ".join(tokens)


def posting_id(source: str, native_id: str) -> str:
    """Stable per-source identity. Re-runs update, never duplicate."""
    source = source.strip().lower()
    native = str(native_id).strip()
    if not source:
        raise ValueError("source is required for a posting id")
    if not native:
        raise ValueError("native_id is required for a posting id")
    return f"{source}:{native}"


def dedupe_key(company_key_value: str, title: str, location: str | None = None) -> str:
    """Cross-source identity for the same opening.

    Keyed on company + title + a coarse location bucket. The bucket is not
    the raw location: 'Tel Aviv' and 'Remote - Israel' both land in the
    Israel bucket, so one job advertised both ways on a company board and
    an aggregator is still recognised as one job. But a same-titled role in
    another country lands in a different bucket and stays a separate job,
    which it is.

    Remaining limitation, accepted: two genuinely distinct openings with
    the same title, at the same company, in the same bucket still collapse
    into one. For this pipeline that is the right trade.
    """
    if not company_key_value:
        raise ValueError("company_key is required for a dedupe key")
    title_norm = normalize_title(title)
    if not title_norm:
        raise ValueError(f"title {title!r} normalized to empty")
    material = f"{company_key_value}|{title_norm}|{location_bucket(location)}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:20]


def raw_hash(payload: Any) -> str:
    """Content hash of a raw source payload, stable across key ordering."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
