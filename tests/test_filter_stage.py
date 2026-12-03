"""Stage 3 wired into the store and the CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from jobpipe.cli import cli
from jobpipe.models import Posting, RemoteMode, Source
from jobpipe.store import Store

CONFIG = Path(__file__).resolve().parents[1] / "config" / "filters.json"


def build(
    title: str,
    native_id: str,
    location: str | None = "Tel Aviv, Israel",
    description: str | None = "Python backend. 1 year.",
    remote: str = "hybrid",
    payload: dict | None = None,
) -> Posting:
    return Posting.build(
        source=Source.GREENHOUSE,
        native_id=native_id,
        title=title,
        company="Example Corp",
        url=f"https://boards.greenhouse.io/example/jobs/{native_id}",
        location=location,
        description=description,
        remote=RemoteMode(remote),
        raw_payload=payload or {"id": native_id, "title": title},
    )


@pytest.fixture
def seeded(store: Store) -> Store:
    store.upsert_posting(build("Junior Software Engineer", "1"))
    store.upsert_posting(build("Senior Software Engineer", "2"))
    store.upsert_posting(build("iOS Developer", "3"))
    return store


# --- store queries -----------------------------------------------------


def test_awaiting_filter_lists_everything_initially(seeded: Store) -> None:
    assert len(seeded.postings_awaiting_filter()) == 3


def test_awaiting_filter_excludes_decided(seeded: Store) -> None:
    p = seeded.get_posting("greenhouse:1")
    assert p is not None
    seeded.record_score(
        posting_id=p.id,
        kind="filter",
        verdict="pass",
        reason="ok",
        rule="all",
        raw_hash_at_score=p.raw_hash,
    )
    remaining = {x.id for x in seeded.postings_awaiting_filter()}
    assert remaining == {"greenhouse:2", "greenhouse:3"}


def test_edited_posting_is_refiltered(seeded: Store) -> None:
    """A decision recorded against old text must not stand. Otherwise an
    edited posting keeps a verdict reached on a description it no longer has."""
    p = seeded.get_posting("greenhouse:1")
    assert p is not None
    seeded.record_score(
        posting_id=p.id,
        kind="filter",
        verdict="pass",
        reason="ok",
        rule="all",
        raw_hash_at_score=p.raw_hash,
    )
    assert "greenhouse:1" not in {x.id for x in seeded.postings_awaiting_filter()}

    seeded.upsert_posting(build("Junior Software Engineer", "1", payload={"id": "1", "v": 2}))
    assert "greenhouse:1" in {x.id for x in seeded.postings_awaiting_filter()}


def test_awaiting_filter_is_canonical_only(store: Store) -> None:
    """One job reachable from two sources must be filtered once."""
    store.upsert_posting(build("Junior Software Engineer", "1"))
    lever = Posting.build(
        source=Source.LEVER,
        native_id="xyz",
        title="Junior Software Engineer",
        company="Example Corp",
        url="https://jobs.lever.co/example/xyz",
        location="Tel Aviv, Israel",
        description="Python.",
        remote=RemoteMode.HYBRID,
        raw_payload={"id": "xyz"},
    )
    store.upsert_posting(lever)
    assert store.count_postings() == 2
    assert len(store.postings_awaiting_filter()) == 1


def test_passing_filter_returns_survivors(seeded: Store) -> None:
    for pid, verdict in (("greenhouse:1", "pass"), ("greenhouse:2", "reject")):
        p = seeded.get_posting(pid)
        assert p is not None
        seeded.record_score(
            posting_id=pid,
            kind="filter",
            verdict=verdict,
            reason="x",
            rule="all",
            raw_hash_at_score=p.raw_hash,
        )
    survivors = [p.id for p in seeded.postings_passing_filter()]
    assert survivors == ["greenhouse:1"]


def test_filter_stats_shape(seeded: Store) -> None:
    rows = [
        ("greenhouse:1", "pass", "all"),
        ("greenhouse:2", "reject", "seniority"),
        ("greenhouse:3", "reject", "core_discipline"),
    ]
    for pid, verdict, rule in rows:
        p = seeded.get_posting(pid)
        assert p is not None
        seeded.record_score(
            posting_id=pid,
            kind="filter",
            verdict=verdict,
            reason="x",
            rule=rule,
            raw_hash_at_score=p.raw_hash,
        )
    stats = seeded.filter_stats()
    assert stats["decided"] == 3
    assert stats["passed"] == 1
    assert stats["rejected"] == 2
    assert stats["pass_rate"] == pytest.approx(1 / 3)
    assert {r["rule"] for r in stats["by_rule"]} == {"seniority", "core_discipline"}
    assert all(0 < r["share"] <= 1 for r in stats["by_rule"])


def test_filter_stats_on_empty_db(store: Store) -> None:
    stats = store.filter_stats()
    assert stats["decided"] == 0
    assert stats["pass_rate"] == 0.0


# --- CLI ---------------------------------------------------------------


def seed_via_cli(db: Path) -> CliRunner:
    runner = CliRunner()
    assert runner.invoke(cli, ["--db", str(db), "store", "init"]).exit_code == 0
    with Store(db) as s:
        s.upsert_posting(build("Junior Software Engineer", "1"))
        s.upsert_posting(build("Senior Software Engineer", "2"))
        s.upsert_posting(build("iOS Developer", "3"))
        s.upsert_posting(build("Software Engineer", "4", description=None))
    return runner


def test_cli_filter_reports_and_records(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    runner = seed_via_cli(db)
    result = runner.invoke(cli, ["--db", str(db), "--filters", str(CONFIG), "score", "filter"])
    assert result.exit_code == 0, result.output
    assert "evaluated=4" in result.output
    assert "pass=1" in result.output
    assert "reject=2" in result.output
    assert "awaiting-description=1" in result.output
    assert "seniority" in result.output

    # a second run has nothing left to decide, and the deferred one stays
    again = runner.invoke(cli, ["--db", str(db), "--filters", str(CONFIG), "score", "filter"])
    assert "evaluated=1" in again.output
    assert "awaiting-description=1" in again.output


def test_cli_filter_dry_run_records_nothing(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    runner = seed_via_cli(db)
    result = runner.invoke(
        cli, ["--db", str(db), "--filters", str(CONFIG), "score", "filter", "--dry-run"]
    )
    assert result.exit_code == 0, result.output
    assert "nothing recorded" in result.output
    with Store(db) as s:
        assert s.filter_stats()["decided"] == 0


def test_cli_filter_respects_limit(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    runner = seed_via_cli(db)
    result = runner.invoke(
        cli, ["--db", str(db), "--filters", str(CONFIG), "score", "filter", "--limit", "2"]
    )
    assert "evaluated=2" in result.output


def test_cli_explain_shows_every_rule(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    runner = seed_via_cli(db)
    result = runner.invoke(
        cli, ["--db", str(db), "--filters", str(CONFIG), "score", "explain", "greenhouse:3"]
    )
    assert result.exit_code == 0, result.output
    for rule in (
        "seniority",
        "core_discipline",
        "target_title",
        "location",
        "experience_years",
        "remote_restriction",
        "work_authorization",
    ):
        assert rule in result.output
    assert "REJECT" in result.output
    assert "matched:" in result.output


def test_cli_explain_flags_an_unfetched_description(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    runner = seed_via_cli(db)
    result = runner.invoke(
        cli, ["--db", str(db), "--filters", str(CONFIG), "score", "explain", "greenhouse:4"]
    )
    assert result.exit_code == 0, result.output
    assert "NOT FETCHED" in result.output
    assert "wait" in result.output


def test_cli_explain_unknown_posting(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    runner = seed_via_cli(db)
    result = runner.invoke(cli, ["--db", str(db), "score", "explain", "greenhouse:nope"])
    assert result.exit_code != 0


def test_cli_stats_after_a_run(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    runner = seed_via_cli(db)
    runner.invoke(cli, ["--db", str(db), "--filters", str(CONFIG), "score", "filter"])
    result = runner.invoke(cli, ["--db", str(db), "score", "stats"])
    assert result.exit_code == 0, result.output
    assert "decided" in result.output
    assert "seniority" in result.output

    as_json = runner.invoke(cli, ["--db", str(db), "score", "stats", "--json"])
    data = json.loads(as_json.output)
    assert data["decided"] == 3
    assert data["passed"] == 1


def test_cli_stats_empty(tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    runner = seed_via_cli(db)
    result = runner.invoke(cli, ["--db", str(db), "score", "stats"])
    assert "no filter decisions recorded yet" in result.output


def test_cli_stats_warns_when_discipline_rejects_too_much(tmp_path: Path) -> None:
    """The calibration guard: an over-broad Tier 1 must announce itself."""
    db = tmp_path / "x.db"
    runner = CliRunner()
    runner.invoke(cli, ["--db", str(db), "store", "init"])
    with Store(db) as s:
        for i in range(4):
            s.upsert_posting(build("iOS Developer", str(i)))
    runner.invoke(cli, ["--db", str(db), "--filters", str(CONFIG), "score", "filter"])
    result = runner.invoke(cli, ["--db", str(db), "score", "stats"])
    assert "probably too broad" in result.output
    assert "pass rate is under 5%" in result.output


def test_filter_before_db_init_is_an_error(tmp_path: Path) -> None:
    runner = CliRunner()
    result = runner.invoke(cli, ["--db", str(tmp_path / "none.db"), "score", "filter"])
    assert result.exit_code != 0
    assert "not initialised" in result.output
