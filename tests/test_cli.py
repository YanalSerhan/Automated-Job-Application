from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from jobpipe.cli import NOT_BUILT_EXIT, cli


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def test_help_lists_every_stage(runner: CliRunner) -> None:
    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    for stage in (
        "profile",
        "sources",
        "normalize",
        "score",
        "digest",
        "tailor",
        "queue",
        "track",
        "store",
    ):
        assert stage in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["profile"],
        ["sources", "fetch"],
        ["sources", "mailbox"],
        ["score", "fit"],
        ["digest", "linkedin"],
        ["tailor"],
        ["queue", "list"],
        ["queue", "submit"],
        ["track", "due"],
        ["track", "report"],
    ],
)
def test_unbuilt_stages_fail_loudly(runner: CliRunner, args: list[str]) -> None:
    """An unbuilt stage must not look like a successful no-op."""
    result = runner.invoke(cli, args)
    assert result.exit_code == NOT_BUILT_EXIT
    assert "not built yet" in result.output
    assert "TODO.md" in result.output


def test_built_stages_are_not_reported_as_unbuilt(runner: CliRunner, tmp_path: Path) -> None:
    """Stage 3 is built. It must no longer claim to be unbuilt."""
    db = tmp_path / "x.db"
    runner.invoke(cli, ["--db", str(db), "store", "init"])
    for args in (["score", "filter"], ["score", "stats"]):
        result = runner.invoke(cli, ["--db", str(db), *args])
        assert "not built yet" not in result.output, args


def test_store_init_then_stats(runner: CliRunner, tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    init = runner.invoke(cli, ["--db", str(db), "store", "init"])
    assert init.exit_code == 0, init.output
    assert "schema version: 1" in init.output
    stats = runner.invoke(cli, ["--db", str(db), "store", "stats"])
    assert stats.exit_code == 0, stats.output
    assert "postings            0" in stats.output


def test_stats_before_init_is_an_error(runner: CliRunner, tmp_path: Path) -> None:
    result = runner.invoke(cli, ["--db", str(tmp_path / "none.db"), "store", "stats"])
    assert result.exit_code != 0
    assert "not initialised" in result.output


def test_normalize_file_end_to_end(runner: CliRunner, tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    fixture = Path(__file__).parent / "fixtures" / "greenhouse_jobs.json"
    assert runner.invoke(cli, ["--db", str(db), "store", "init"]).exit_code == 0

    first = runner.invoke(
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
    assert first.exit_code == 0, first.output
    assert "new=3" in first.output

    # re-running the same file must update, never duplicate
    second = runner.invoke(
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
    assert second.exit_code == 0, second.output
    assert "unchanged=3" in second.output

    stats = runner.invoke(cli, ["--db", str(db), "store", "stats", "--json"])
    data = json.loads(stats.output)
    assert data["postings_total"] == 3
    assert data["source_runs_total"] == 2


def test_normalize_file_dry_run_writes_nothing(runner: CliRunner, tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    fixture = Path(__file__).parent / "fixtures" / "greenhouse_jobs.json"
    runner.invoke(cli, ["--db", str(db), "store", "init"])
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
            "--dry-run",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "nothing written" in result.output
    stats = runner.invoke(cli, ["--db", str(db), "store", "stats", "--json"])
    assert json.loads(stats.output)["postings_total"] == 0


def test_normalize_file_reports_failures_and_exits_nonzero(
    runner: CliRunner, tmp_path: Path
) -> None:
    db = tmp_path / "x.db"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps([{"id": 1, "title": "X"}]), encoding="utf-8")  # no absolute_url
    runner.invoke(cli, ["--db", str(db), "store", "init"])
    result = runner.invoke(
        cli,
        ["--db", str(db), "normalize", "file", str(bad), "--source", "greenhouse", "--token", "t"],
    )
    assert result.exit_code == 1
    assert "FAILED" in result.output or "failed=1" in result.output


def test_normalize_file_rejects_records_without_an_id(runner: CliRunner, tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps([{"title": "X"}]), encoding="utf-8")
    result = runner.invoke(cli, ["normalize", "file", str(bad), "--source", "greenhouse"])
    assert result.exit_code != 0
    assert "no id" in result.output


def test_normalize_sources_marks_what_is_built(runner: CliRunner) -> None:
    result = runner.invoke(cli, ["normalize", "sources"])
    assert result.exit_code == 0
    assert "greenhouse" in result.output
    assert "branch B (manual)" in result.output  # linkedin_email is labelled


def test_store_show_and_duplicates(runner: CliRunner, tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    fixture = Path(__file__).parent / "fixtures" / "greenhouse_jobs.json"
    runner.invoke(cli, ["--db", str(db), "store", "init"])
    runner.invoke(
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
    show = runner.invoke(cli, ["--db", str(db), "store", "show", "greenhouse:4567890"])
    assert show.exit_code == 0, show.output
    payload = json.loads(show.output)
    assert payload["title"] == "Software Engineer, Backend"
    assert "raw_payload" not in payload  # omitted unless --raw

    missing = runner.invoke(cli, ["--db", str(db), "store", "show", "greenhouse:nope"])
    assert missing.exit_code != 0

    dups = runner.invoke(cli, ["--db", str(db), "store", "duplicates"])
    assert dups.exit_code == 0
    assert "no duplicate groups" in dups.output


def test_store_runs_reports_fetch_outcomes(runner: CliRunner, tmp_path: Path) -> None:
    db = tmp_path / "x.db"
    fixture = Path(__file__).parent / "fixtures" / "greenhouse_jobs.json"
    runner.invoke(cli, ["--db", str(db), "store", "init"])
    runner.invoke(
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
    result = runner.invoke(cli, ["--db", str(db), "store", "runs"])
    assert result.exit_code == 0
    assert "greenhouse" in result.output
    assert "fetched=3" in result.output
