"""Redaction tests. All data here is synthetic: no real PII in the repo."""

from __future__ import annotations

import logging

import pytest

from jobpipe.logging_setup import setup_logging
from jobpipe.redact import Redactor, parse_extra_literals


@pytest.mark.parametrize(
    "text",
    [
        "call 051-111-2222 today",
        "0511112222",
        "+972 51 111 2222",
        "+972-51-111-2222",
        "(051) 111-2222",
    ],
)
def test_phone_shapes_are_masked(text: str) -> None:
    assert "[phone redacted]" in Redactor()(text)


@pytest.mark.parametrize(
    "text",
    [
        # Regression: a salary range has ten digits and one separator. An
        # earlier phone pattern masked it, destroying a field the pipeline
        # legitimately logs.
        "salary 25000-32000 ILS monthly",
        "comp band 100000-150000",
        "2026-12-03T14:00:00Z",
        "fetched 1234 records in 12.3s",
        "posting greenhouse:4567890 scored 0.72",
        "http 429 after 3 retries",
    ],
)
def test_non_phone_numbers_survive(text: str) -> None:
    assert Redactor()(text) == text


def test_email_masked() -> None:
    assert Redactor()("write to someone@example.com now") == "write to [email redacted] now"


@pytest.mark.parametrize(
    "text",
    [
        "key sk-ant-api03-AAAABBBBCCCCDDDD1234",
        "Authorization: Bearer abcdefghij0123456789",
        "token ghp_AAAABBBBCCCCDDDDEEEEFFFF1234",
    ],
)
def test_secrets_masked(text: str) -> None:
    assert "[secret redacted]" in Redactor()(text)


def test_url_credentials_masked() -> None:
    out = Redactor()("https://user:supersecretvalue@imap.example.com/x")
    assert "supersecretvalue" not in out
    assert "[credentials redacted]" in out


def test_extra_literals_masked_case_insensitively() -> None:
    r = Redactor(["Jane Qunexample"])
    assert r("applicant JANE QUNEXAMPLE applied") == "applicant [redacted] applied"


def test_short_literals_ignored() -> None:
    """A two-character literal would shred unrelated log text."""
    r = Redactor(["ab"])
    assert r("about absolutely nothing") == "about absolutely nothing"


def test_parse_extra_literals() -> None:
    assert parse_extra_literals(" a name , 051-111-2222 ,, ") == ["a name", "051-111-2222"]
    assert parse_extra_literals(None) == []


def test_logging_handler_redacts_message_and_extras(caplog, capsys) -> None:
    setup_logging(level="INFO", redact_extra=["Jane Qunexample"])
    log = logging.getLogger("jobpipe.test")
    log.info(
        "applied for %s",
        "role",
        extra={"applicant": "Jane Qunexample", "email": "someone@example.com", "count": 3},
    )
    err = capsys.readouterr().err
    assert "Jane Qunexample" not in err
    assert "someone@example.com" not in err
    assert "[redacted]" in err
    assert "[email redacted]" in err
    assert "count=3" in err


def test_logging_redacts_nested_extra_structures(capsys) -> None:
    setup_logging(level="INFO")
    logging.getLogger("jobpipe.test").warning(
        "payload", extra={"contact": {"email": "someone@example.com", "phone": "051-111-2222"}}
    )
    err = capsys.readouterr().err
    assert "someone@example.com" not in err
    assert "051-111-2222" not in err
