"""Greenhouse job-board normalizer.

Stage 1 scope: the payload -> Posting mapping only. The HTTP fetcher is
stage 2. Keeping the mapping here means stage 2 adds transport, not parsing.

Endpoint this maps (read-only, public, documented):
    https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true
"""

from __future__ import annotations

import html
import re
from typing import Any

from jobpipe.models import Posting, RawRecord, Source
from jobpipe.normalize import (
    NormalizeContext,
    NormalizeError,
    parse_datetime,
    parse_remote,
    register,
    require_fields,
)

# Fields the mapping below depends on. If Greenhouse renames one of these,
# require_fields raises instead of yielding postings with empty titles.
REQUIRED_FIELDS = ("id", "title", "absolute_url")

# A <br> or a list item ends a line; a paragraph or block ends a block.
# Treating both the same ran paragraphs together into one wall of text.
_LINE_END_RE = re.compile(r"(?i)<br\s*/?>|</li>|</tr>")
_BLOCK_END_RE = re.compile(r"(?i)</p>|</div>|</h[1-6]>|</ul>|</ol>|</table>|</blockquote>")
_TAG_RE = re.compile(r"<[^>]+>")
_BLANKS_RE = re.compile(r"\n{3,}")


def html_to_text(raw: str | None) -> str | None:
    """Greenhouse returns HTML-escaped markup in `content`."""
    if not raw:
        return None
    text = html.unescape(raw)
    text = _LINE_END_RE.sub("\n", text)
    text = _BLOCK_END_RE.sub("\n\n", text)
    text = _TAG_RE.sub("", text)
    text = html.unescape(text)
    text = "\n".join(line.strip() for line in text.splitlines())
    text = _BLANKS_RE.sub("\n\n", text).strip()
    return text or None


def _location_name(payload: dict[str, Any]) -> str | None:
    location = payload.get("location")
    if isinstance(location, dict):
        name = location.get("name")
        if name:
            return str(name)
    offices = payload.get("offices")
    if isinstance(offices, list):
        names = [str(o.get("name")) for o in offices if isinstance(o, dict) and o.get("name")]
        if names:
            return ", ".join(names)
    return None


def _company_name(payload: dict[str, Any], record: RawRecord, ctx: NormalizeContext) -> str:
    """Resolve the employer.

    The jobs-list response does not reliably carry a company name -- the
    board token is the company identity. So: payload, then the context
    default (set from the sources.md row), then the token itself. Failing
    all three is an error, not a guess: a Posting with the wrong company
    breaks the duplicate-application guard.
    """
    for key in ("company_name", "company"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    if ctx.default_company and ctx.default_company.strip():
        return ctx.default_company.strip()
    if record.source_token and record.source_token.strip():
        return record.source_token.strip()
    raise NormalizeError(
        f"greenhouse:{record.native_id}: no company name in the payload and no "
        "default_company or source_token in context. Set the company for this "
        "board token in sources.md."
    )


@register(Source.GREENHOUSE)
def normalize_greenhouse(record: RawRecord, ctx: NormalizeContext) -> Posting:
    payload = record.payload
    require_fields(payload, REQUIRED_FIELDS, source=Source.GREENHOUSE)

    location = _location_name(payload)
    description = html_to_text(payload.get("content"))

    return Posting.build(
        source=Source.GREENHOUSE,
        native_id=str(payload["id"]),
        title=str(payload["title"]),
        company=_company_name(payload, record, ctx),
        url=str(payload["absolute_url"]),
        location=location,
        remote=parse_remote(location, str(payload.get("title") or "")),
        description=description,
        posted_at=parse_datetime(payload.get("first_published") or payload.get("updated_at")),
        raw_payload=payload,
        source_token=record.source_token,
        company_aliases=ctx.company_aliases,
    )
