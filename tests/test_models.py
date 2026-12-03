from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from jobpipe.models import Posting, RawRecord, RemoteMode, Salary, SalaryPeriod, Source


def build(**overrides) -> Posting:
    kwargs = {
        "source": Source.GREENHOUSE,
        "native_id": "4567890",
        "title": "Software Engineer",
        "company": "Acme Ltd",
        "url": "https://boards.greenhouse.io/acme/jobs/4567890",
    }
    kwargs.update(overrides)
    return Posting.build(**kwargs)


def test_build_derives_every_key() -> None:
    p = build()
    assert p.id == "greenhouse:4567890"
    assert p.company_key == "acme"
    assert p.dedupe_key and len(p.dedupe_key) == 20
    assert p.raw_hash


def test_id_must_match_source_and_native_id() -> None:
    """Guards the store: a mismatched id would insert a duplicate row."""
    p = build()
    with pytest.raises(ValidationError):
        Posting(**{**p.model_dump(), "id": "lever:999"})


def test_title_and_company_whitespace_collapsed() -> None:
    assert build(title="  Software   Engineer ").title == "Software Engineer"


@pytest.mark.parametrize("bad", ["", "   ", "\t\n"])
def test_empty_title_rejected(bad: str) -> None:
    with pytest.raises((ValidationError, ValueError)):
        build(title=bad)


@pytest.mark.parametrize(
    "bad", ["ftp://x.co/j", "boards.greenhouse.io/x", "javascript:alert(1)", ""]
)
def test_non_http_url_rejected(bad: str) -> None:
    with pytest.raises((ValidationError, ValueError)):
        build(url=bad)


def test_blank_location_becomes_none() -> None:
    assert build(location="   ").location is None


def test_naive_datetime_is_treated_as_utc() -> None:
    p = build(posted_at=datetime(2026, 11, 20, 9, 0, 0))
    assert p.posted_at == datetime(2026, 11, 20, 9, 0, 0, tzinfo=UTC)


def test_aware_datetime_converted_to_utc() -> None:
    p = build(posted_at=datetime(2026, 11, 20, 9, 0, 0, tzinfo=timezone(timedelta(hours=-5))))
    assert p.posted_at == datetime(2026, 11, 20, 14, 0, 0, tzinfo=UTC)


def test_salary_currency_uppercased() -> None:
    assert Salary(currency=" ils ").currency == "ILS"


def test_salary_inverted_range_rejected() -> None:
    with pytest.raises(ValidationError):
        Salary(min_amount=50000, max_amount=10000)


def test_salary_negative_rejected() -> None:
    with pytest.raises(ValidationError):
        Salary(min_amount=-1)


def test_salary_is_empty() -> None:
    assert Salary(raw="competitive").is_empty
    assert not Salary(min_amount=1).is_empty
    assert Salary().period is SalaryPeriod.UNKNOWN


def test_unknown_field_rejected() -> None:
    """extra='forbid' stops a typo'd field from being silently dropped."""
    p = build()
    with pytest.raises(ValidationError):
        Posting(**{**p.model_dump(), "titel": "typo"})


def test_remote_defaults_to_unknown() -> None:
    assert build().remote is RemoteMode.UNKNOWN


def test_linkedin_email_is_the_manual_branch() -> None:
    """Branch B must never reach an automated submission."""
    assert Source.LINKEDIN_EMAIL.is_manual_branch
    assert not Source.GREENHOUSE.is_manual_branch
    assert not Source.LEVER.is_manual_branch


def test_raw_record_requires_a_native_id() -> None:
    with pytest.raises(ValidationError):
        RawRecord(source=Source.LEVER, native_id="  ", payload={})


def test_raw_record_keeps_payload_verbatim() -> None:
    payload = {"id": 1, "nested": {"a": [1, 2]}}
    assert RawRecord(source=Source.LEVER, native_id="1", payload=payload).payload == payload
