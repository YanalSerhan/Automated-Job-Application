"""Config tests. Secrets here are synthetic."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from jobpipe.config import ConfigError, Settings, load_dotenv
from jobpipe.logging_setup import setup_logging

ENV_KEYS = [
    "JOBPIPE_DB_PATH",
    "JOBPIPE_OUT_DIR",
    "JOBPIPE_LOG_LEVEL",
    "JOBPIPE_REDACT_EXTRA",
    "JOBPIPE_CONTACT_EMAIL",
    "JOBPIPE_USER_AGENT_NAME",
    "JOBPIPE_REQUEST_DELAY_SECONDS",
    "JOBPIPE_REQUEST_TIMEOUT_SECONDS",
    "JOBPIPE_MAX_RETRIES",
    "JOBPIPE_FIT_THRESHOLD",
    "JOBPIPE_LLM_MODEL",
    "JOBPIPE_LLM_MAX_CALLS_PER_RUN",
    "ANTHROPIC_API_KEY",
    "JOBPIPE_IMAP_HOST",
    "JOBPIPE_IMAP_PORT",
    "JOBPIPE_IMAP_USER",
    "JOBPIPE_IMAP_PASSWORD",
    "JOBPIPE_IMAP_LABEL",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_dotenv_parses_comments_blanks_and_quotes(tmp_path: Path, monkeypatch) -> None:
    env = tmp_path / ".env"
    env.write_text(
        '# a comment\n\nJOBPIPE_LOG_LEVEL="debug"\n'
        "JOBPIPE_CONTACT_EMAIL='alias@example.com'\n"
        "NOT_AN_ASSIGNMENT\n",
        encoding="utf-8",
    )
    loaded = load_dotenv(env)
    assert loaded == {"JOBPIPE_LOG_LEVEL": "debug", "JOBPIPE_CONTACT_EMAIL": "alias@example.com"}


def test_dotenv_does_not_override_the_real_environment(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("JOBPIPE_LOG_LEVEL", "ERROR")
    env = tmp_path / ".env"
    env.write_text("JOBPIPE_LOG_LEVEL=DEBUG\n", encoding="utf-8")
    load_dotenv(env)
    assert Settings.from_env(dotenv=None).log_level == "ERROR"


def test_dotenv_override_when_asked(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("JOBPIPE_LOG_LEVEL", "ERROR")
    env = tmp_path / ".env"
    env.write_text("JOBPIPE_LOG_LEVEL=DEBUG\n", encoding="utf-8")
    load_dotenv(env, override=True)
    assert Settings.from_env(dotenv=None).log_level == "DEBUG"


def test_missing_dotenv_is_not_an_error(tmp_path: Path) -> None:
    assert load_dotenv(tmp_path / "absent") == {}


def test_from_env_reads_values(monkeypatch) -> None:
    monkeypatch.setenv("JOBPIPE_DB_PATH", "/tmp/x.db")
    monkeypatch.setenv("JOBPIPE_FIT_THRESHOLD", "0.8")
    monkeypatch.setenv("JOBPIPE_MAX_RETRIES", "5")
    monkeypatch.setenv("JOBPIPE_REDACT_EXTRA", "a name, 051-111-2222")
    s = Settings.from_env(dotenv=None)
    assert str(s.db_path) == "/tmp/x.db"
    assert s.fit_threshold == 0.8
    assert s.max_retries == 5
    assert s.redact_extra == ["a name", "051-111-2222"]


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("JOBPIPE_FIT_THRESHOLD", "high"),
        ("JOBPIPE_MAX_RETRIES", "3.5"),
        ("JOBPIPE_REQUEST_DELAY_SECONDS", "slow"),
    ],
)
def test_unparseable_numbers_fail_loudly(monkeypatch, key: str, value: str) -> None:
    monkeypatch.setenv(key, value)
    with pytest.raises(ConfigError) as exc:
        Settings.from_env(dotenv=None)
    assert key in str(exc.value)


def test_user_agent_requires_a_contact_address() -> None:
    """specs.md requires an honest User-Agent on every outbound request."""
    with pytest.raises(ConfigError) as exc:
        _ = Settings().user_agent
    assert "JOBPIPE_CONTACT_EMAIL" in str(exc.value)


def test_user_agent_format() -> None:
    ua = Settings(contact_email="alias@example.com").user_agent
    assert ua.startswith("jobpipe/")
    assert "(+alias@example.com)" in ua


def test_require_for_network_rejects_no_rate_limit() -> None:
    """Rate limiting is not optional."""
    s = Settings(contact_email="alias@example.com", request_delay_seconds=0)
    with pytest.raises(ConfigError) as exc:
        s.require_for_network()
    assert "rate limiting" in str(exc.value)


def test_require_for_network_passes_when_configured() -> None:
    Settings(contact_email="alias@example.com", request_delay_seconds=2.0).require_for_network()


def test_require_for_llm_needs_a_key() -> None:
    with pytest.raises(ConfigError):
        Settings().require_for_llm()


@pytest.mark.parametrize("threshold", [0.0, 1.0, 1.5, -0.2])
def test_require_for_llm_rejects_out_of_range_threshold(threshold: float) -> None:
    s = Settings(anthropic_api_key="sk-test-synthetic-value", fit_threshold=threshold)
    with pytest.raises(ConfigError):
        s.require_for_llm()


def test_repr_masks_secrets() -> None:
    """An accidental print(settings) or a traceback must not leak a key."""
    s = Settings(
        anthropic_api_key="sk-ant-synthetic-key-value",
        imap_password="synthetic-password",
        redact_extra=["a name"],
    )
    text = repr(s)
    assert "sk-ant-synthetic-key-value" not in text
    assert "synthetic-password" not in text
    assert "a name" not in text
    assert "anthropic_api_key=<set>" in text
    assert "imap_password=<set>" in text
    assert str(s) == text


def test_repr_marks_unset_secrets() -> None:
    assert "anthropic_api_key=<unset>" in repr(Settings())


def test_json_log_file_is_valid_and_redacted(tmp_path: Path) -> None:
    """Logs on disk are the real PII risk: check the file, not just stderr."""
    log_path = tmp_path / "logs" / "run.jsonl"
    setup_logging(level="INFO", redact_extra=["Jane Qunexample"], log_file=log_path)
    logging.getLogger("jobpipe.test").info(
        "queued application",
        extra={
            "applicant": "Jane Qunexample",
            "email": "someone@example.com",
            "phone": "051-111-2222",
            "posting_id": "greenhouse:1",
        },
    )
    for handler in logging.getLogger("jobpipe").handlers:
        handler.flush()

    raw = log_path.read_text(encoding="utf-8")
    assert "Jane Qunexample" not in raw
    assert "someone@example.com" not in raw
    assert "051-111-2222" not in raw

    record = json.loads(raw.strip().splitlines()[-1])
    assert record["level"] == "INFO"
    assert record["msg"] == "queued application"
    assert record["posting_id"] == "greenhouse:1"
    assert record["applicant"] == "[redacted]"
    assert record["email"] == "[email redacted]"


def test_setup_logging_replaces_handlers_instead_of_stacking(tmp_path: Path) -> None:
    setup_logging(level="INFO")
    setup_logging(level="INFO")
    assert len(logging.getLogger("jobpipe").handlers) == 1


def test_exception_tracebacks_are_redacted(tmp_path: Path, capsys) -> None:
    """Regression: exc_info is rendered by the formatter, not the filter, so
    an exception message carrying an address once bypassed redaction."""
    log_path = tmp_path / "run.jsonl"
    setup_logging(level="INFO", log_file=log_path)
    log = logging.getLogger("jobpipe.test")
    try:
        raise RuntimeError("imap login failed for someone@example.com")
    except RuntimeError:
        log.exception("stage failed")
    for handler in logging.getLogger("jobpipe").handlers:
        handler.flush()

    raw = log_path.read_text(encoding="utf-8")
    assert "someone@example.com" not in raw
    assert "[email redacted]" in raw
    record = json.loads(raw.strip().splitlines()[-1])
    assert "RuntimeError" in record["exc"]
    assert "someone@example.com" not in capsys.readouterr().err


def test_credentialed_url_in_a_traceback_is_redacted(tmp_path: Path) -> None:
    log_path = tmp_path / "run.jsonl"
    setup_logging(level="INFO", log_file=log_path)
    try:
        raise ConnectionError("https://user:synthetic-secret-value@imap.example.com failed")
    except ConnectionError:
        logging.getLogger("jobpipe.test").exception("fetch failed")
    for handler in logging.getLogger("jobpipe").handlers:
        handler.flush()
    raw = log_path.read_text(encoding="utf-8")
    assert "synthetic-secret-value" not in raw
