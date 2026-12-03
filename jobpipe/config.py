"""Settings, loaded from the environment and an optional .env file.

Secrets are never printed. Settings.__repr__ masks them, so an accidental
``print(settings)`` or a traceback cannot leak a key into a log or a terminal.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, fields
from pathlib import Path

from jobpipe import __version__
from jobpipe.redact import parse_extra_literals

_SECRET_FIELDS = frozenset({"anthropic_api_key", "imap_password", "redact_extra"})


class ConfigError(RuntimeError):
    """Raised when configuration required by a stage is missing or invalid."""


def load_dotenv(path: str | Path = ".env", *, override: bool = False) -> dict[str, str]:
    """Minimal .env reader. The real environment wins unless override=True."""
    p = Path(path)
    loaded: dict[str, str] = {}
    if not p.is_file():
        return loaded
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if not key:
            continue
        if override or key not in os.environ:
            os.environ[key] = value
        loaded[key] = value
    return loaded


def _env_str(name: str, default: str = "") -> str:
    """An env var set to an empty string means "unset", so the default wins.

    .env.example ships keys with blank values and tells you to fill them in.
    Without this, a key left blank would override its default with "" --
    silently emptying the model name or pointing the database at the cwd.
    """
    return os.environ.get(name, "").strip() or default


def _env_float(name: str, default: float) -> float:
    raw = _env_str(name)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc


def _env_int(name: str, default: int) -> int:
    raw = _env_str(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


@dataclass
class Settings:
    db_path: Path = Path("data/jobpipe.db")
    out_dir: Path = Path("out")
    log_level: str = "INFO"
    redact_extra: list[str] = field(default_factory=list)

    contact_email: str = ""
    user_agent_name: str = "jobpipe"
    request_delay_seconds: float = 2.0
    request_timeout_seconds: float = 20.0
    max_retries: int = 3

    fit_threshold: float = 0.55  # D9: lowered from 0.65; needs calibration
    llm_model: str = "claude-sonnet-5-5"
    llm_max_calls_per_run: int = 120
    anthropic_api_key: str = ""

    imap_host: str = ""
    imap_port: int = 993
    imap_user: str = ""
    imap_password: str = ""
    imap_label: str = "job-alerts/linkedin"

    @classmethod
    def from_env(cls, *, dotenv: str | Path | None = ".env") -> Settings:
        if dotenv is not None:
            load_dotenv(dotenv)
        return cls(
            db_path=Path(_env_str("JOBPIPE_DB_PATH", "data/jobpipe.db")),
            out_dir=Path(_env_str("JOBPIPE_OUT_DIR", "out")),
            log_level=_env_str("JOBPIPE_LOG_LEVEL", "INFO").upper() or "INFO",
            redact_extra=parse_extra_literals(_env_str("JOBPIPE_REDACT_EXTRA")),
            contact_email=_env_str("JOBPIPE_CONTACT_EMAIL"),
            user_agent_name=_env_str("JOBPIPE_USER_AGENT_NAME", "jobpipe"),
            request_delay_seconds=_env_float("JOBPIPE_REQUEST_DELAY_SECONDS", 2.0),
            request_timeout_seconds=_env_float("JOBPIPE_REQUEST_TIMEOUT_SECONDS", 20.0),
            max_retries=_env_int("JOBPIPE_MAX_RETRIES", 3),
            fit_threshold=_env_float("JOBPIPE_FIT_THRESHOLD", 0.55),
            llm_model=_env_str("JOBPIPE_LLM_MODEL", "claude-sonnet-5-5"),
            llm_max_calls_per_run=_env_int("JOBPIPE_LLM_MAX_CALLS_PER_RUN", 120),
            anthropic_api_key=_env_str("ANTHROPIC_API_KEY"),
            imap_host=_env_str("JOBPIPE_IMAP_HOST"),
            imap_port=_env_int("JOBPIPE_IMAP_PORT", 993),
            imap_user=_env_str("JOBPIPE_IMAP_USER"),
            imap_password=_env_str("JOBPIPE_IMAP_PASSWORD"),
            imap_label=_env_str("JOBPIPE_IMAP_LABEL", "job-alerts/linkedin"),
        )

    @property
    def user_agent(self) -> str:
        """Honest User-Agent, required on every outbound request (specs.md)."""
        if not self.contact_email:
            raise ConfigError(
                "JOBPIPE_CONTACT_EMAIL is not set. specs.md requires an honest "
                "User-Agent with a contact address on every outbound request. "
                "Use a dedicated alias, not your primary address: it is sent "
                "to third-party servers in a header."
            )
        return f"{self.user_agent_name}/{__version__} (+{self.contact_email})"

    def require_for_network(self) -> None:
        """Fail loudly before any outbound request if etiquette is unconfigured."""
        _ = self.user_agent
        if self.request_delay_seconds <= 0:
            raise ConfigError(
                "JOBPIPE_REQUEST_DELAY_SECONDS must be > 0: rate limiting is not optional."
            )

    def require_for_llm(self) -> None:
        if not self.anthropic_api_key:
            raise ConfigError("ANTHROPIC_API_KEY is not set (needed for stages 5 and 7).")
        if not 0.0 < self.fit_threshold < 1.0:
            raise ConfigError(
                f"JOBPIPE_FIT_THRESHOLD must be between 0 and 1, got {self.fit_threshold}"
            )

    def __repr__(self) -> str:
        parts = []
        for f in fields(self):
            value = getattr(self, f.name)
            if f.name in _SECRET_FIELDS:
                parts.append(f"{f.name}={'<set>' if value else '<unset>'}")
            else:
                parts.append(f"{f.name}={value!r}")
        return f"Settings({', '.join(parts)})"

    __str__ = __repr__
