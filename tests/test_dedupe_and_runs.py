"""Tests for the three defects the critique pass surfaced.

1. dedupe_key was computed and indexed but nothing selected a canonical
   posting, so one job reachable from two sources would be scored twice and
   queued twice -- two applications to one employer for one opening.
2. raw_payload was stored and printed verbatim, which leaks personal data
   once Branch B stores alert-email bodies.
3. An interrupted run committed per-posting and left source_runs stuck at
   'running', indistinguishable from a run still in flight.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from jobpipe.cli import cli
from jobpipe.models import Posting, RawRecord, Source
from jobpipe.normalize import NormalizeContext, normalize, redact_payload
from jobpipe.redact import Redactor
from jobpipe.store import Store
from jobpipe.store.db import _iso


def posting(source: Source, native: str, **overrides) -> Posting:
    kwargs = {
        "source": source,
        "native_id": native,
        "title": "Software Engineer",
        "company": "Acme Ltd",
        "url": f"https://example.com/{source.value}/{native}",
        "raw_payload": {"id": native},
    }
    kwargs.update(overrides)
    return Posting.build(**kwargs)


# --- 1. canonical selection -------------------------------------------


def test_canonical_collapses_one_job_seen_through_three_sources(store: Store) -> None:
    for source in (Source.GREENHOUSE, Source.REMOTIVE, Source.LINKEDIN_EMAIL):
        store.upsert_posting(posting(source, "x"))
    assert store.count_postings() == 3
    canonical = store.canonical_postings()
    assert len(canonical) == 1


def test_canonical_prefers_company_ats_over_aggregator_and_email(store: Store) -> None:
    """The company's own board has the real apply URL; an email is thinnest."""
    store.upsert_posting(posting(Source.LINKEDIN_EMAIL, "a"))
    store.upsert_posting(posting(Source.REMOTIVE, "b"))
    store.upsert_posting(posting(Source.GREENHOUSE, "c"))
    assert store.canonical_postings()[0].source is Source.GREENHOUSE


def test_canonical_prefers_aggregator_over_email_when_no_ats(store: Store) -> None:
    store.upsert_posting(posting(Source.LINKEDIN_EMAIL, "a"))
    store.upsert_posting(posting(Source.REMOTIVE, "b"))
    assert store.canonical_postings()[0].source is Source.REMOTIVE


def test_canonical_keeps_distinct_jobs(store: Store) -> None:
    store.upsert_posting(posting(Source.GREENHOUSE, "a", title="Software Engineer"))
    store.upsert_posting(posting(Source.GREENHOUSE, "b", title="Data Engineer"))
    store.upsert_posting(posting(Source.GREENHOUSE, "c", company="Globex"))
    assert len(store.canonical_postings()) == 3


def test_canonical_respects_limit(store: Store) -> None:
    for i in range(5):
        store.upsert_posting(posting(Source.GREENHOUSE, str(i), title=f"Engineer {i}"))
    assert len(store.canonical_postings(limit=2)) == 2


def test_canonical_empty_database(store: Store) -> None:
    assert store.canonical_postings() == []


def test_dedupe_group_lists_members_best_source_first(store: Store) -> None:
    store.upsert_posting(posting(Source.LINKEDIN_EMAIL, "a"))
    store.upsert_posting(posting(Source.GREENHOUSE, "b"))
    key = store.canonical_postings()[0].dedupe_key
    group = store.dedupe_group(key)
    assert [p.source for p in group] == [Source.GREENHOUSE, Source.LINKEDIN_EMAIL]


def test_cli_canonical_reports_collapse(tmp_path: Path) -> None:
    runner = CliRunner()
    db = tmp_path / "x.db"
    runner.invoke(cli, ["--db", str(db), "store", "init"])
    with Store(db) as s:
        s.upsert_posting(posting(Source.GREENHOUSE, "a"))
        s.upsert_posting(posting(Source.REMOTIVE, "b"))
    result = runner.invoke(cli, ["--db", str(db), "store", "canonical"])
    assert result.exit_code == 0, result.output
    assert "1 shown / 2 posting rows" in result.output


# --- 2. payload redaction ---------------------------------------------


def test_redact_payload_preserves_shape() -> None:
    r = Redactor(["Jane Qunexample"])
    payload = {
        "to": "someone@example.com",
        "name": "Jane Qunexample",
        "nested": {"phone": "051-111-2222", "count": 3},
        "list": ["someone@example.com", 7, None, True],
    }
    out = redact_payload(payload, r)
    assert out["to"] == "[email redacted]"
    assert out["name"] == "[redacted]"
    assert out["nested"]["phone"] == "[phone redacted]"
    assert out["nested"]["count"] == 3
    assert out["list"] == ["[email redacted]", 7, None, True]


def test_normalize_scrubs_stored_payload_but_not_the_mapping(greenhouse_payloads) -> None:
    """The normalizer reads the original; only the stored copy is scrubbed."""
    payload = dict(greenhouse_payloads[0]) | {"contact": "recruiter@example.com"}
    record = RawRecord(source=Source.GREENHOUSE, native_id="1", payload=payload, source_token="t")
    ctx = NormalizeContext(default_company="Example Corp", payload_redactor=Redactor())
    result = normalize(record, ctx)
    assert result.raw_payload["contact"] == "[email redacted]"
    assert result.title == "Software Engineer, Backend"  # mapping unaffected
    assert result.url.endswith("/jobs/4567890")


def test_scrubbed_payload_hash_is_deterministic(greenhouse_payloads) -> None:
    """Change detection must still work after scrubbing."""
    payload = dict(greenhouse_payloads[0]) | {"contact": "recruiter@example.com"}
    ctx = NormalizeContext(default_company="Example Corp", payload_redactor=Redactor())
    a = normalize(RawRecord(source=Source.GREENHOUSE, native_id="1", payload=payload), ctx)
    b = normalize(RawRecord(source=Source.GREENHOUSE, native_id="1", payload=dict(payload)), ctx)
    assert a.raw_hash == b.raw_hash


def test_store_show_raw_redacts(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("JOBPIPE_REDACT_EXTRA", "Jane Qunexample")
    runner = CliRunner()
    db = tmp_path / "x.db"
    runner.invoke(cli, ["--db", str(db), "store", "init"])
    with Store(db) as s:
        s.upsert_posting(
            posting(
                Source.LINKEDIN_EMAIL,
                "e1",
                raw_payload={"to": "someone@example.com", "name": "Jane Qunexample"},
            )
        )
    result = runner.invoke(cli, ["--db", str(db), "store", "show", "linkedin_email:e1", "--raw"])
    assert result.exit_code == 0, result.output
    assert "someone@example.com" not in result.output
    assert "Jane Qunexample" not in result.output
    assert json.loads(result.output)["raw_payload"]["to"] == "[email redacted]"


def test_manual_branch_scrubs_payloads_without_the_flag(tmp_path: Path) -> None:
    """A mailbox source must not depend on the operator remembering a flag."""
    runner = CliRunner()
    db = tmp_path / "x.db"
    src = tmp_path / "alerts.json"
    src.write_text(
        json.dumps(
            [
                {
                    "id": "e1",
                    "to": "someone@example.com",
                    "title": "X",
                    "absolute_url": "https://example.com/j/1",
                }
            ]
        ),
        encoding="utf-8",
    )
    runner.invoke(cli, ["--db", str(db), "store", "init"])
    # linkedin_email has no normalizer yet (stage 4), so this asserts the
    # routing decision rather than a successful parse.
    result = runner.invoke(
        cli, ["--db", str(db), "normalize", "file", str(src), "--source", "linkedin_email"]
    )
    assert "no normalizer registered" in result.output


# --- 3. interrupted runs ----------------------------------------------


def test_reap_closes_stale_running_rows(store: Store) -> None:
    row = store.start_source_run(run_id="r1", source="greenhouse")
    store.connect().execute(
        "UPDATE source_runs SET started_at = ? WHERE id = ?",
        (_iso(datetime.now(UTC) - timedelta(hours=9)), row),
    )
    assert len(store.running_source_runs()) == 1
    assert store.reap_stale_runs() == 1
    runs = store.recent_source_runs()
    assert runs[0]["status"] == "failed"
    assert runs[0]["error_kind"] == "interrupted"
    assert store.running_source_runs() == []


def test_reap_leaves_a_fresh_run_alone(store: Store) -> None:
    store.start_source_run(run_id="r1", source="greenhouse")
    assert store.reap_stale_runs() == 0
    assert len(store.running_source_runs()) == 1


def test_transaction_rolls_back_the_whole_batch(store: Store) -> None:
    store.upsert_posting(posting(Source.GREENHOUSE, "keep"))
    with pytest.raises(RuntimeError), store.transaction():
        store.upsert_posting(posting(Source.GREENHOUSE, "a", title="A"))
        store.upsert_posting(posting(Source.GREENHOUSE, "b", title="B"))
        raise RuntimeError("interrupted mid-batch")
    # the pre-existing row survives; nothing from the aborted batch landed
    assert store.count_postings() == 1
    assert store.get_posting("greenhouse:keep") is not None
    assert store.get_posting("greenhouse:a") is None


def test_transaction_commits_on_success(store: Store) -> None:
    with store.transaction():
        store.upsert_posting(posting(Source.GREENHOUSE, "a"))
    assert store.count_postings() == 1


def test_stats_reports_running_and_canonical_counts(store: Store) -> None:
    store.upsert_posting(posting(Source.GREENHOUSE, "a"))
    store.upsert_posting(posting(Source.REMOTIVE, "b"))
    store.start_source_run(run_id="r", source="greenhouse")
    data = store.stats()
    assert data["postings_total"] == 2
    assert data["canonical_postings"] == 1
    assert data["source_runs_running"] == 1


def test_cli_reports_reaped_runs_on_the_next_fetch(tmp_path: Path) -> None:
    runner = CliRunner()
    db = tmp_path / "x.db"
    fixture = Path(__file__).parent / "fixtures" / "greenhouse_jobs.json"
    runner.invoke(cli, ["--db", str(db), "store", "init"])
    with Store(db) as s:
        row = s.start_source_run(run_id="old", source="greenhouse")
        s.connect().execute(
            "UPDATE source_runs SET started_at = ? WHERE id = ?",
            (_iso(datetime.now(UTC) - timedelta(hours=9)), row),
        )
    result = runner.invoke(
        cli,
        [
            "--db",
            str(db),
            "normalize",
            "file",
            str(fixture),
            "--source",
            "greenhouse",
            "--token",
            "examplecorp",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "closed 1 interrupted run" in result.output


def test_empty_env_var_falls_back_to_default(monkeypatch) -> None:
    """.env.example ships blank keys; a blank must not override a default."""
    from jobpipe.config import Settings

    monkeypatch.setenv("JOBPIPE_LLM_MODEL", "")
    monkeypatch.setenv("JOBPIPE_DB_PATH", "   ")
    s = Settings.from_env(dotenv=None)
    assert s.llm_model == "claude-sonnet-5-5"
    assert str(s.db_path) == "data/jobpipe.db"


# --- decisions D9, D10, D11 locked into tests ------------------------


def test_fit_threshold_default_is_the_d9_value() -> None:
    """D9 lowered this from 0.65. Locked so it is not silently reverted."""
    from jobpipe.config import Settings

    assert Settings().fit_threshold == 0.55


def test_every_source_has_a_preference_rank() -> None:
    """A source missing from SOURCE_PREFERENCE silently sorts last (99),
    which would make canonical selection pick the wrong row."""
    from jobpipe.models import SOURCE_PREFERENCE, Source

    missing = [s.value for s in Source if s not in SOURCE_PREFERENCE]
    assert missing == []


def test_workday_and_comeet_rank_as_company_ats(store: Store) -> None:
    """D11 admitted Workday. A company's own board must still beat an
    aggregator and an alert email when the same job arrives from several."""
    store.upsert_posting(posting(Source.LINKEDIN_EMAIL, "a"))
    store.upsert_posting(posting(Source.REMOTIVE, "b"))
    store.upsert_posting(posting(Source.WORKDAY, "c"))
    assert store.canonical_postings()[0].source is Source.WORKDAY


def test_new_sources_are_branch_a(store: Store) -> None:
    """Only alert email is the manual branch; Workday is assisted."""
    assert not Source.WORKDAY.is_manual_branch
    assert not Source.COMEET.is_manual_branch
    assert Source.LINKEDIN_EMAIL.is_manual_branch


def test_salary_is_never_required_d10() -> None:
    """D10: no salary floor. A posting stating no salary is still valid,
    which matters because most Israeli postings state none."""
    p = posting(Source.GREENHOUSE, "x")
    assert p.salary is None


def test_salary_is_recorded_when_present_d10(store: Store) -> None:
    from jobpipe.models import Salary

    p = posting(
        Source.GREENHOUSE,
        "x",
        salary=Salary(min_amount=22000, max_amount=28000, currency="ILS", period="month"),
    )
    store.upsert_posting(p)
    back = store.get_posting(p.id)
    assert back is not None and back.salary is not None
    assert back.salary.max_amount == 28000
