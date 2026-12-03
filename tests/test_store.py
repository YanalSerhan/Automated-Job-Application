from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

import pytest

from jobpipe.models import Posting, Salary, Source
from jobpipe.store import Store, UpsertStatus
from jobpipe.store.db import StoreError


def make_posting(**overrides) -> Posting:
    kwargs = {
        "source": Source.GREENHOUSE,
        "native_id": "4567890",
        "title": "Software Engineer",
        "company": "Acme Ltd",
        "url": "https://boards.greenhouse.io/acme/jobs/4567890",
        "location": "Tel Aviv, Israel",
        "raw_payload": {"id": 4567890, "title": "Software Engineer"},
    }
    kwargs.update(overrides)
    return Posting.build(**kwargs)


def test_migrate_creates_schema_and_is_idempotent(tmp_path) -> None:
    s = Store(tmp_path / "a.db")
    first = s.migrate()
    assert first == [1]
    assert s.schema_version() == 1
    assert s.migrate() == []  # second run applies nothing
    assert s.schema_version() == 1
    tables = {
        r["name"] for r in s.connect().execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"postings", "scores", "applications", "events", "source_runs"} <= tables
    s.close()


def test_migrate_creates_parent_directory(tmp_path) -> None:
    s = Store(tmp_path / "nested" / "deeper" / "a.db")
    s.migrate()
    assert (tmp_path / "nested" / "deeper" / "a.db").exists()
    s.close()


def test_foreign_keys_are_enforced(store: Store) -> None:
    """PRAGMA foreign_keys must actually be on, or orphan scores accumulate."""
    with pytest.raises(sqlite3.IntegrityError):
        store.record_score(
            posting_id="greenhouse:does-not-exist",
            kind="filter",
            verdict="reject",
            reason="nope",
        )


def test_upsert_new_then_unchanged(store: Store) -> None:
    p = make_posting()
    assert store.upsert_posting(p).status is UpsertStatus.NEW
    again = store.upsert_posting(p)
    assert again.status is UpsertStatus.UNCHANGED
    assert again.content_changed is False
    assert store.count_postings() == 1


def test_unchanged_upsert_bumps_times_seen_and_last_seen(store: Store) -> None:
    p = make_posting(seen_at=datetime(2026, 11, 1, tzinfo=UTC))
    store.upsert_posting(p)
    later = make_posting(seen_at=datetime(2026, 11, 10, tzinfo=UTC))
    store.upsert_posting(later)
    row = (
        store.connect()
        .execute("SELECT times_seen, first_seen_at, last_seen_at, content_changed_at FROM postings")
        .fetchone()
    )
    assert row["times_seen"] == 2
    assert row["first_seen_at"].startswith("2026-11-01")  # preserved
    assert row["last_seen_at"].startswith("2026-11-10")  # refreshed
    assert row["content_changed_at"] is None  # content did not change


def test_changed_payload_marks_update(store: Store) -> None:
    store.upsert_posting(make_posting())
    changed = make_posting(
        title="Software Engineer II",
        raw_payload={"id": 4567890, "title": "Software Engineer II"},
    )
    result = store.upsert_posting(changed)
    assert result.status is UpsertStatus.UPDATED
    assert result.content_changed is True
    stored = store.get_posting(changed.id)
    assert stored is not None
    assert stored.title == "Software Engineer II"
    row = store.connect().execute("SELECT content_changed_at FROM postings").fetchone()
    assert row["content_changed_at"] is not None


def test_first_seen_at_survives_a_content_change(store: Store) -> None:
    store.upsert_posting(make_posting(seen_at=datetime(2026, 11, 1, tzinfo=UTC)))
    store.upsert_posting(
        make_posting(
            seen_at=datetime(2026, 12, 1, tzinfo=UTC),
            raw_payload={"id": 4567890, "v": 2},
        )
    )
    row = store.connect().execute("SELECT first_seen_at FROM postings").fetchone()
    assert row["first_seen_at"].startswith("2026-11-01")


def test_application_history_survives_a_refetch(store: Store) -> None:
    """specs.md: never lose application history."""
    p = make_posting()
    store.upsert_posting(p)
    app_id = store.record_application(
        posting_id=p.id,
        company_key=p.company_key,
        company=p.company,
        title=p.title,
        status="submitted",
        submitted_at="2026-11-21T10:00:00+00:00",
    )
    # a later fetch sees an edited posting
    store.upsert_posting(make_posting(title="Software Engineer II", raw_payload={"id": 1, "v": 2}))
    apps = store.applications_for_company(p.company_key)
    assert len(apps) == 1
    assert apps[0]["id"] == app_id
    assert apps[0]["status"] == "submitted"
    assert apps[0]["submitted_at"] == "2026-11-21T10:00:00+00:00"
    assert apps[0]["title"] == "Software Engineer"  # snapshot, not the new title


def test_duplicate_application_guard_query_sees_company_variants(store: Store) -> None:
    """The guard keys on company_key, so Ltd/Israel variants are one employer."""
    a = make_posting(company="Acme Ltd")
    b = make_posting(
        source=Source.LEVER,
        native_id="xyz",
        company="Acme Israel",
        url="https://jobs.lever.co/acme/xyz",
        raw_payload={"id": "xyz"},
    )
    store.upsert_posting(a)
    store.upsert_posting(b)
    store.record_application(
        posting_id=a.id,
        company_key=a.company_key,
        company=a.company,
        title=a.title,
        status="submitted",
    )
    assert b.company_key == a.company_key
    assert len(store.applications_for_company(b.company_key)) == 1


def test_cross_source_duplicate_groups(store: Store) -> None:
    store.upsert_posting(make_posting())
    store.upsert_posting(
        make_posting(
            source=Source.LEVER,
            native_id="xyz",
            company="Acme, Inc.",
            url="https://jobs.lever.co/acme/xyz",
            raw_payload={"id": "xyz"},
        )
    )
    groups = store.duplicate_groups()
    assert len(groups) == 1
    assert groups[0]["n"] == 2
    assert "greenhouse" in groups[0]["sources"] and "lever" in groups[0]["sources"]


def test_distinct_titles_are_not_duplicates(store: Store) -> None:
    store.upsert_posting(make_posting())
    store.upsert_posting(
        make_posting(
            source=Source.LEVER,
            native_id="xyz",
            title="Data Engineer",
            url="https://jobs.lever.co/acme/xyz",
            raw_payload={"id": "xyz"},
        )
    )
    assert store.duplicate_groups() == []


def test_score_requires_a_reason(store: Store) -> None:
    """A posting that vanishes without a logged reason is a bug."""
    p = make_posting()
    store.upsert_posting(p)
    with pytest.raises(StoreError):
        store.record_score(posting_id=p.id, kind="filter", verdict="reject", reason="   ")


def test_scores_recorded_and_retrieved(store: Store) -> None:
    p = make_posting()
    store.upsert_posting(p)
    store.record_score(
        posting_id=p.id,
        kind="filter",
        verdict="reject",
        rule="seniority",
        reason="title contains 'Senior'",
    )
    store.record_score(
        posting_id=p.id,
        kind="fit",
        verdict="pass",
        score=0.78,
        reason="strong python match",
        detail={"gaps": ["no industry experience"]},
        raw_hash_at_score=p.raw_hash,
        model="test-model",
    )
    assert len(store.scores_for(p.id)) == 2
    fit = store.scores_for(p.id, kind="fit")
    assert fit[0]["score"] == pytest.approx(0.78)
    assert "gaps" in fit[0]["detail"]


def test_invalid_score_kind_rejected_by_schema(store: Store) -> None:
    p = make_posting()
    store.upsert_posting(p)
    with pytest.raises(sqlite3.IntegrityError):
        store.record_score(posting_id=p.id, kind="guesswork", verdict="pass", reason="x")


def test_source_run_lifecycle(store: Store) -> None:
    run_id = store.new_run_id()
    row_id = store.start_source_run(run_id=run_id, source="greenhouse", source_token="acme")
    store.finish_source_run(
        row_id,
        status="failed",
        records_fetched=7,
        error_kind="HTTPError",
        error_message="429 Too Many Requests",
    )
    runs = store.recent_source_runs()
    assert runs[0]["status"] == "failed"
    assert runs[0]["records_fetched"] == 7
    assert runs[0]["error_kind"] == "HTTPError"


def test_invalid_source_run_status_rejected(store: Store) -> None:
    row_id = store.start_source_run(run_id="r", source="greenhouse")
    with pytest.raises(StoreError):
        store.finish_source_run(row_id, status="probably-fine")


def test_salary_round_trips(store: Store) -> None:
    p = make_posting(
        salary=Salary(
            min_amount=25000, max_amount=32000, currency="ILS", period="month", raw="25-32k/mo"
        )
    )
    store.upsert_posting(p)
    back = store.get_posting(p.id)
    assert back is not None and back.salary is not None
    assert back.salary.min_amount == 25000
    assert back.salary.currency == "ILS"
    assert back.salary.period.value == "month"


def test_posting_round_trips_without_salary(store: Store) -> None:
    p = make_posting()
    store.upsert_posting(p)
    back = store.get_posting(p.id)
    assert back is not None
    assert back.salary is None
    assert back.model_dump() == p.model_dump()


def test_get_missing_posting_returns_none(store: Store) -> None:
    assert store.get_posting("greenhouse:nope") is None


def test_iter_postings_filters(store: Store) -> None:
    store.upsert_posting(make_posting())
    store.upsert_posting(
        make_posting(
            source=Source.LEVER,
            native_id="xyz",
            url="https://jobs.lever.co/a/xyz",
            raw_payload={"id": "xyz"},
        )
    )
    assert len(list(store.iter_postings(source=Source.LEVER))) == 1
    assert len(list(store.iter_postings(company_key="acme"))) == 2
    assert len(list(store.iter_postings(limit=1))) == 1


def test_stats_shape(store: Store) -> None:
    p = make_posting()
    store.upsert_posting(p)
    store.record_score(posting_id=p.id, kind="filter", verdict="pass", reason="ok")
    store.record_application(
        posting_id=p.id,
        company_key=p.company_key,
        company=p.company,
        title=p.title,
        status="queued",
    )
    data = store.stats()
    assert data["postings_total"] == 1
    assert data["distinct_companies"] == 1
    assert data["applications_total"] == 1
    assert data["postings_by_source"][0]["source"] == "greenhouse"
    assert data["applications_by_status"][0]["status"] == "queued"


def test_events_are_appended(store: Store) -> None:
    store.record_event(
        entity_type="posting",
        entity_id="greenhouse:1",
        event="seen",
        payload={"source": "greenhouse"},
    )
    store.record_event(entity_type="posting", entity_id="greenhouse:1", event="scored")
    rows = store.connect().execute("SELECT * FROM events ORDER BY id").fetchall()
    assert [r["event"] for r in rows] == ["seen", "scored"]
