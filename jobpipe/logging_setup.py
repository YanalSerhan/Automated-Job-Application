"""Structured logging with mandatory redaction.

Every handler installed here carries the redaction filter. A log line is
the easiest place for personal data to escape, so redaction is wired into
setup rather than left to each call site.
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from jobpipe.redact import Redactor

_RESERVED = frozenset(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {
    "message",
    "asctime",
    "taskName",
}


class RedactingFilter(logging.Filter):
    """Rewrites the rendered message, every extra field, and the traceback.

    The traceback matters as much as the message. ``exc_info`` is rendered by
    the formatter, not the filter, so an exception whose text carries an
    address or a credentialed URL -- an IMAP failure, an httpx error -- would
    otherwise reach the log file verbatim. It is rendered and redacted here,
    then cleared, so no handler downstream can re-render the raw original.
    """

    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self._redactor = redactor
        self._exc_formatter = logging.Formatter()

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._redactor(record.getMessage())
        record.args = ()

        if record.exc_info is not None:
            rendered = self._exc_formatter.formatException(record.exc_info)
            record.exc_text = self._redactor(rendered)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = self._redactor(record.exc_text)
        if record.stack_info:
            record.stack_info = self._redactor(record.stack_info)

        for key, value in list(record.__dict__.items()):
            if key in _RESERVED or key.startswith("_"):
                continue
            if isinstance(value, str):
                record.__dict__[key] = self._redactor(value)
            elif isinstance(value, (list, tuple, dict, int, float, bool, type(None))):
                record.__dict__[key] = json.loads(self._redactor(json.dumps(value, default=str)))
            else:
                record.__dict__[key] = self._redactor(str(value))
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line, for the log file."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = value
        if record.exc_text:
            payload["exc"] = record.exc_text
        elif record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        if record.stack_info:
            payload["stack"] = record.stack_info
        return json.dumps(payload, default=str, ensure_ascii=False)


class ConsoleFormatter(logging.Formatter):
    """Human-readable, with extras appended as key=value."""

    def format(self, record: logging.LogRecord) -> str:
        base = f"{record.levelname:<8} {record.name:<24} {record.getMessage()}"
        extras = {
            k: v for k, v in record.__dict__.items() if k not in _RESERVED and not k.startswith("_")
        }
        if extras:
            base += "  " + " ".join(f"{k}={v}" for k, v in extras.items())
        if record.exc_text:
            base += "\n" + record.exc_text
        elif record.exc_info:
            base += "\n" + self.formatException(record.exc_info)
        if record.stack_info:
            base += "\n" + record.stack_info
        return base


def setup_logging(
    *,
    level: str = "INFO",
    redact_extra: Sequence[str] = (),
    log_file: str | Path | None = None,
) -> Redactor:
    """Install console (and optional JSONL file) handlers, both redacting.

    Returns the Redactor so callers can scrub strings bound for stdout too.
    """
    redactor = Redactor(redact_extra)
    pii_filter = RedactingFilter(redactor)

    root = logging.getLogger("jobpipe")
    root.setLevel(level)
    root.propagate = False
    for handler in list(root.handlers):
        root.removeHandler(handler)

    console = logging.StreamHandler(stream=sys.stderr)
    console.setFormatter(ConsoleFormatter())
    console.addFilter(pii_filter)
    root.addHandler(console)

    if log_file is not None:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(path, encoding="utf-8")
        file_handler.setFormatter(JsonFormatter())
        file_handler.addFilter(pii_filter)
        root.addHandler(file_handler)

    return redactor


def get_logger(name: str) -> logging.Logger:
    """Logger under the jobpipe root, so it inherits the redaction filter."""
    return logging.getLogger(name if name.startswith("jobpipe") else f"jobpipe.{name}")
