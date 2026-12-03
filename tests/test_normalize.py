from __future__ import annotations

from datetime import UTC, datetime

import pytest

from jobpipe.models import RawRecord, RemoteMode, Source
from jobpipe.normalize import (
    NormalizeContext,
    NormalizeError,
    SourceSchemaError,
    normalize,
    normalize_many,
    parse_datetime,
    parse_remote,
    registered_sources,
    require_fields,
)
from jobpipe.sources.greenhouse import html_to_text


@pytest.fixture
def ctx() -> NormalizeContext:
    return NormalizeContext(default_company="Example Corp")


def test_greenhouse_is_registered() -> None:
    assert Source.GREENHOUSE in registered_sources()


def test_fixture_normalizes_completely(greenhouse_records, ctx) -> None:
    postings, failures = normalize_many(greenhouse_records, ctx)
    assert failures == []
    assert len(postings) == 3
    assert {p.id for p in postings} == {
        "greenhouse:4567890",
        "greenhouse:4567891",
        "greenhouse:4567892",
    }


def test_fixture_field_mapping(greenhouse_records, ctx) -> None:
    first = normalize(greenhouse_records[0], ctx)
    assert first.title == "Software Engineer, Backend"
    assert first.company == "Example Corp"
    assert first.company_key == "example"
    assert first.location == "Tel Aviv, Israel"
    assert first.url.endswith("/jobs/4567890")
    assert first.posted_at == datetime(2026, 11, 20, 14, 0, tzinfo=UTC)  # -05:00 -> UTC
    assert first.description is not None
    assert "Python & SQL" in first.description  # HTML entities decoded
    assert "<p>" not in first.description  # markup stripped


def test_null_location_falls_back_to_offices(greenhouse_records, ctx) -> None:
    second = normalize(greenhouse_records[1], ctx)
    assert second.location == "Remote - Israel"
    assert second.remote is RemoteMode.REMOTE


def test_hybrid_detected_and_null_content_tolerated(greenhouse_records, ctx) -> None:
    third = normalize(greenhouse_records[2], ctx)
    assert third.remote is RemoteMode.HYBRID
    assert third.description is None


def test_renamed_field_raises_schema_error(greenhouse_payloads, ctx) -> None:
    """A source quietly renaming a field must break loudly, not yield nothing."""
    payload = dict(greenhouse_payloads[0])
    payload["url"] = payload.pop("absolute_url")  # the rename
    record = RawRecord(source=Source.GREENHOUSE, native_id="1", payload=payload)
    with pytest.raises(SourceSchemaError) as exc:
        normalize(record, ctx)
    assert "absolute_url" in str(exc.value)


def test_one_bad_record_does_not_abort_the_batch(greenhouse_payloads, ctx) -> None:
    good = greenhouse_payloads[0]
    broken = {k: v for k, v in greenhouse_payloads[1].items() if k != "title"}
    records = [
        RawRecord(source=Source.GREENHOUSE, native_id="a", payload=good),
        RawRecord(source=Source.GREENHOUSE, native_id="b", payload=broken),
        RawRecord(source=Source.GREENHOUSE, native_id="c", payload=greenhouse_payloads[2]),
    ]
    postings, failures = normalize_many(records, ctx)
    assert len(postings) == 2
    assert len(failures) == 1
    assert failures[0].native_id == "b"
    assert "title" in failures[0].error
    assert failures[0].payload_keys


def test_missing_company_is_an_error_not_a_guess(greenhouse_payloads) -> None:
    """A wrong company breaks the duplicate-application guard, so refuse."""
    record = RawRecord(source=Source.GREENHOUSE, native_id="1", payload=greenhouse_payloads[0])
    with pytest.raises(NormalizeError) as exc:
        normalize(record, NormalizeContext())
    assert "sources.md" in str(exc.value)


def test_source_token_used_as_company_fallback(greenhouse_payloads) -> None:
    record = RawRecord(
        source=Source.GREENHOUSE,
        native_id="1",
        payload=greenhouse_payloads[0],
        source_token="examplecorp",
    )
    assert normalize(record, NormalizeContext()).company == "examplecorp"


def test_payload_company_name_wins(greenhouse_payloads, ctx) -> None:
    payload = dict(greenhouse_payloads[0]) | {"company_name": "Payload Co"}
    record = RawRecord(source=Source.GREENHOUSE, native_id="1", payload=payload)
    assert normalize(record, ctx).company == "Payload Co"


def test_unregistered_source_raises(greenhouse_payloads, ctx) -> None:
    record = RawRecord(source=Source.LEVER, native_id="1", payload=greenhouse_payloads[0])
    with pytest.raises(NormalizeError) as exc:
        normalize(record, ctx)
    assert "no normalizer registered" in str(exc.value)


def test_raw_payload_is_preserved_for_renormalization(greenhouse_records, ctx) -> None:
    posting = normalize(greenhouse_records[0], ctx)
    assert posting.raw_payload["internal_job_id"] == 1122334


def test_require_fields_passes_when_present() -> None:
    require_fields({"a": 1, "b": 2}, ("a", "b"), source=Source.GREENHOUSE)


def test_require_fields_lists_all_missing() -> None:
    with pytest.raises(SourceSchemaError) as exc:
        require_fields({"a": 1}, ("a", "b", "c"), source=Source.LEVER)
    assert "'b'" in str(exc.value) and "'c'" in str(exc.value)


def test_require_fields_treats_null_as_present() -> None:
    """A null value is a real answer; a missing key is a schema change."""
    require_fields({"location": None}, ("location",), source=Source.GREENHOUSE)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-11-25T11:30:00Z", datetime(2026, 11, 25, 11, 30, tzinfo=UTC)),
        ("2026-11-25T11:30:00+00:00", datetime(2026, 11, 25, 11, 30, tzinfo=UTC)),
        ("2026-11-25", datetime(2026, 11, 25, 0, 0, tzinfo=UTC)),
        (1764070200000, datetime(2025, 11, 25, 11, 30, tzinfo=UTC)),  # Lever epoch ms
        (None, None),
        ("", None),
        ("not a date", None),
    ],
)
def test_parse_datetime_shapes(value, expected) -> None:
    assert parse_datetime(value) == expected


def test_parse_datetime_passes_through_datetimes() -> None:
    naive = datetime(2026, 1, 1, 12, 0)
    assert parse_datetime(naive) == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("texts", "expected"),
    [
        (("Remote - Israel",), RemoteMode.REMOTE),
        (("Hybrid - Haifa",), RemoteMode.HYBRID),
        (("Tel Aviv office, on-site",), RemoteMode.ONSITE),
        (("Tel Aviv, Israel",), RemoteMode.UNKNOWN),
        ((None, None), RemoteMode.UNKNOWN),
        (("Remote", "Hybrid"), RemoteMode.HYBRID),  # hybrid is more specific
    ],
)
def test_parse_remote(texts, expected) -> None:
    assert parse_remote(*texts) is expected


def test_html_to_text_handles_none_and_entities() -> None:
    assert html_to_text(None) is None
    assert html_to_text("") is None
    assert html_to_text("<p>A &amp; B</p><p>C</p>") == "A & B\n\nC"
