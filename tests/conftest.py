"""Make the package importable from a clean checkout, with no install step."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import jobpipe.sources  # noqa: E402,F401 -- registers the normalizers
from jobpipe.models import RawRecord, Source  # noqa: E402
from jobpipe.store import Store  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def store(tmp_path: Path) -> Store:
    s = Store(tmp_path / "test.db")
    s.migrate()
    yield s
    s.close()


@pytest.fixture
def greenhouse_payloads() -> list[dict]:
    data = json.loads((FIXTURES / "greenhouse_jobs.json").read_text(encoding="utf-8"))
    return data["jobs"]


@pytest.fixture
def greenhouse_records(greenhouse_payloads: list[dict]) -> list[RawRecord]:
    return [
        RawRecord(
            source=Source.GREENHOUSE,
            native_id=str(job["id"]),
            payload=job,
            source_token="examplecorp",
        )
        for job in greenhouse_payloads
    ]
