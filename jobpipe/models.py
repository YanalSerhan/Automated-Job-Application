"""The shared schema. Both source branches produce exactly these types.

specs.md: "Both branches share one Posting schema, one scorer, one database.
Only the final step differs."
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from jobpipe.identity import company_key as build_company_key
from jobpipe.identity import dedupe_key as build_dedupe_key
from jobpipe.identity import posting_id as build_posting_id
from jobpipe.identity import raw_hash as build_raw_hash


def utcnow() -> datetime:
    return datetime.now(UTC)


class Source(enum.StrEnum):
    """Where a raw record came from. Branch A is automatable; Branch B is not."""

    GREENHOUSE = "greenhouse"
    LEVER = "lever"
    ASHBY = "ashby"
    WORKABLE = "workable"
    WORKDAY = "workday"
    COMEET = "comeet"
    ADZUNA = "adzuna"
    REMOTIVE = "remotive"
    ARBEITNOW = "arbeitnow"
    WEWORKREMOTELY = "weworkremotely"
    LINKEDIN_EMAIL = "linkedin_email"

    @property
    def is_manual_branch(self) -> bool:
        """True for sources that may never end in an automated submission."""
        return self is Source.LINKEDIN_EMAIL


# Which source to trust when the same job arrives from several.
# A company's own ATS carries the authoritative description and the real
# apply URL; an aggregator is a copy; an alert email is the thinnest record
# and may never be submitted automatically. Lower number wins.
SOURCE_PREFERENCE: dict[Source, int] = {
    Source.GREENHOUSE: 0,
    Source.LEVER: 0,
    Source.ASHBY: 0,
    Source.WORKABLE: 0,
    Source.WORKDAY: 0,
    Source.COMEET: 0,
    Source.ADZUNA: 1,
    Source.REMOTIVE: 1,
    Source.ARBEITNOW: 1,
    Source.WEWORKREMOTELY: 1,
    Source.LINKEDIN_EMAIL: 2,
}


class RemoteMode(enum.StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"


class SalaryPeriod(enum.StrEnum):
    YEAR = "year"
    MONTH = "month"
    WEEK = "week"
    DAY = "day"
    HOUR = "hour"
    UNKNOWN = "unknown"


class Salary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    min_amount: float | None = None
    max_amount: float | None = None
    currency: str | None = None
    period: SalaryPeriod = SalaryPeriod.UNKNOWN
    raw: str | None = None

    @field_validator("currency")
    @classmethod
    def _upper_currency(cls, v: str | None) -> str | None:
        return v.strip().upper() if v and v.strip() else None

    @model_validator(mode="after")
    def _check_range(self) -> Self:
        lo, hi = self.min_amount, self.max_amount
        if lo is not None and lo < 0:
            raise ValueError("salary min_amount cannot be negative")
        if hi is not None and hi < 0:
            raise ValueError("salary max_amount cannot be negative")
        if lo is not None and hi is not None and lo > hi:
            raise ValueError(f"salary min {lo} exceeds max {hi}")
        return self

    @property
    def is_empty(self) -> bool:
        return self.min_amount is None and self.max_amount is None


class RawRecord(BaseModel):
    """One untransformed record as a source returned it.

    The payload is kept verbatim so a posting can be re-normalized after a
    normalizer bug is fixed, without re-fetching from the source.
    """

    model_config = ConfigDict(extra="forbid")

    source: Source
    native_id: str
    payload: dict[str, Any]
    fetched_at: datetime = Field(default_factory=utcnow)
    source_token: str | None = None

    @field_validator("native_id")
    @classmethod
    def _native_id_present(cls, v: str) -> str:
        v = str(v).strip()
        if not v:
            raise ValueError("native_id is empty: the source gave no stable identifier")
        return v


class Posting(BaseModel):
    """A normalized job posting. The one schema the whole pipeline speaks."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    id: str
    source: Source
    source_native_id: str
    dedupe_key: str

    title: str
    company: str
    company_key: str
    location: str | None = None
    remote: RemoteMode = RemoteMode.UNKNOWN
    url: str
    description: str | None = None
    posted_at: datetime | None = None
    salary: Salary | None = None

    raw_hash: str
    raw_payload: dict[str, Any] = Field(default_factory=dict, repr=False)
    source_token: str | None = None

    first_seen_at: datetime = Field(default_factory=utcnow)
    last_seen_at: datetime = Field(default_factory=utcnow)

    @field_validator("title", "company")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("title and company must be non-empty")
        return v

    @field_validator("location", "description")
    @classmethod
    def _blank_to_none(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        return v or None

    @field_validator("url")
    @classmethod
    def _http_url(cls, v: str) -> str:
        v = v.strip()
        if not v.lower().startswith(("http://", "https://")):
            raise ValueError(f"url must be http(s), got {v!r}")
        return v

    @field_validator("posted_at", "first_seen_at", "last_seen_at")
    @classmethod
    def _tz_aware_utc(cls, v: datetime | None) -> datetime | None:
        if v is None:
            return None
        return v.replace(tzinfo=UTC) if v.tzinfo is None else v.astimezone(UTC)

    @model_validator(mode="after")
    def _keys_consistent(self) -> Self:
        """The id must always be derivable from source + native id.

        Without this, a hand-built Posting can carry an id that does not
        match its source, and the store's upsert silently writes a second
        row for a posting it already has.
        """
        expected = build_posting_id(self.source.value, self.source_native_id)
        if self.id != expected:
            raise ValueError(
                f"id {self.id!r} is inconsistent with source/native_id (expected {expected!r})"
            )
        if not self.company_key:
            raise ValueError("company_key is empty")
        if not self.dedupe_key:
            raise ValueError("dedupe_key is empty")
        return self

    @classmethod
    def build(
        cls,
        *,
        source: Source,
        native_id: str,
        title: str,
        company: str,
        url: str,
        location: str | None = None,
        remote: RemoteMode = RemoteMode.UNKNOWN,
        description: str | None = None,
        posted_at: datetime | None = None,
        salary: Salary | None = None,
        raw_payload: dict[str, Any] | None = None,
        source_token: str | None = None,
        company_aliases: dict[str, str] | None = None,
        seen_at: datetime | None = None,
    ) -> Posting:
        """The only sane way to construct a Posting: derives every key.

        Use this rather than the constructor so an identity key can never be
        forgotten or computed two different ways in two different places.
        """
        payload = raw_payload or {}
        ck = build_company_key(company, company_aliases)
        now = seen_at or utcnow()
        return cls(
            id=build_posting_id(source.value, native_id),
            source=source,
            source_native_id=str(native_id).strip(),
            dedupe_key=build_dedupe_key(ck, title, location),
            title=title,
            company=company,
            company_key=ck,
            location=location,
            remote=remote,
            url=url,
            description=description,
            posted_at=posted_at,
            salary=salary,
            raw_hash=build_raw_hash(payload),
            raw_payload=payload,
            source_token=source_token,
            first_seen_at=now,
            last_seen_at=now,
        )
