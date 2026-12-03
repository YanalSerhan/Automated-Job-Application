"""Run the CLI as a real process.

Why this file exists: every other test imports the package through
conftest.py, which imports ``jobpipe.sources`` and therefore registers the
normalizers as a side effect. That hid a real bug -- ``cli.py`` did not
import the source package, so the installed command ran with an empty
registry and failed to normalize every record, while the suite stayed green.

These tests spawn a subprocess with no conftest, so they exercise what the
user actually runs.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).parent / "fixtures" / "greenhouse_jobs.json"


def run_cli(*args: str, db: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "PYTHONPATH": str(ROOT),
        "HOME": "/tmp",
        "JOBPIPE_LOG_LEVEL": "WARNING",
    }
    if db is not None:
        env["JOBPIPE_DB_PATH"] = str(db)
    return subprocess.run(
        [sys.executable, "-m", "jobpipe.cli", *args],
        capture_output=True,
        text=True,
        env=env,
        cwd="/tmp",
        timeout=60,
        check=False,
    )


def test_normalizers_are_registered_in_a_real_process() -> None:
    """Regression: the CLI ran with an empty normalizer registry."""
    result = run_cli("normalize", "sources")
    assert result.returncode == 0, result.stderr
    greenhouse_line = next(
        line for line in result.stdout.splitlines() if "greenhouse" in line
    )
    assert greenhouse_line.strip().startswith("yes"), result.stdout


def test_full_pipeline_in_a_real_process(tmp_path: Path) -> None:
    db = tmp_path / "e2e.db"
    assert run_cli("store", "init", db=db).returncode == 0

    load = run_cli(
        "normalize", "file", str(FIXTURE),
        "--source", "greenhouse", "--token", "examplecorp",
        db=db,
    )
    assert load.returncode == 0, load.stderr
    assert "new=3" in load.stdout

    stats = run_cli("store", "stats", "--json", db=db)
    assert stats.returncode == 0, stats.stderr
    data = json.loads(stats.stdout)
    assert data["postings_total"] == 3
    assert data["canonical_postings"] == 3

    show = run_cli("store", "show", "greenhouse:4567891", db=db)
    assert show.returncode == 0, show.stderr
    assert json.loads(show.stdout)["remote"] == "remote"


def test_stats_human_output_reports_running_runs(tmp_path: Path) -> None:
    db = tmp_path / "e2e.db"
    run_cli("store", "init", db=db)
    result = run_cli("store", "stats", db=db)
    assert result.returncode == 0, result.stderr
    assert "running)" in result.stdout


@pytest.mark.parametrize("args", [("tailor",), ("queue", "submit"), ("sources", "fetch")])
def test_unbuilt_stages_exit_two_in_a_real_process(args: tuple[str, ...]) -> None:
    result = run_cli(*args)
    assert result.returncode == 2
    assert "not built yet" in result.stdout + result.stderr
