"""Settings, read from the environment (see .env.example at the repo root)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from psycopg.conninfo import make_conninfo

from .tokens import VerifyKeys

# The repo root holds db/migrations and .env. From a source checkout it is found from this file; in a container
# or an installed wheel, set CW_REPO.
REPO = Path(os.environ.get("CW_REPO") or Path(__file__).resolve().parents[4])


def _load_dotenv(path: Path = REPO / ".env") -> None:
    """Fill unset variables from the repo's .env, if there is one. Real environment values win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


_load_dotenv()


# How long one request may spend running a step of a run, in seconds (docs/adr/0009-time-budgets.md): no model call
# starts that could end later. The web app waits this long plus a margin (apps/web/lib/agent.ts), read from the same
# CW_STEP_BUDGET_SECONDS; tests/test_guards.py keeps the two defaults equal.
STEP_BUDGET_SECONDS = 300


def _setting_or_file(name: str) -> str:
    """A setting from the environment, or from the file named by `<name>_FILE` (a mounted secret)."""
    if os.environ.get(name):
        return os.environ[name]
    if os.environ.get(f"{name}_FILE"):
        return Path(os.environ[f"{name}_FILE"]).read_text()
    raise SystemExit(f"{name} is not set; run `casewarden-agent-keys` (see .env.example)")


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise SystemExit(f"{name} is not set; copy .env.example to .env")
    return value


@dataclass(frozen=True)
class Settings:
    db_host: str = field(default_factory=lambda: _env("CW_DB_HOST", "127.0.0.1"))
    db_port: int = field(default_factory=lambda: int(_env("CW_DB_PORT", "55432")))
    db_name: str = field(default_factory=lambda: _env("CW_DB_NAME", "casewarden"))
    model: str = field(default_factory=lambda: _env("CW_MODEL", "fake"))
    ollama_url: str = field(default_factory=lambda: _env("CW_OLLAMA_URL", "http://localhost:11434"))
    ollama_model: str = field(default_factory=lambda: _env("CW_OLLAMA_MODEL", ""))
    embedder: str = field(default_factory=lambda: _env("CW_EMBEDDER", "hash"))
    # A key of rerank.MODELS to rerank with, or empty for none. Needs the optional `rerank` dependency group and
    # the pinned model in the local cache; the Docker images have neither, so the stack runs without one.
    reranker: str | None = field(default_factory=lambda: _env("CW_RERANKER", "") or None)
    # How many steps of runs the agent service runs in the background at once; an action beyond that is refused
    # with 503 before it writes anything.
    step_workers: int = field(default_factory=lambda: int(_env("CW_STEP_WORKERS", "4")))
    # How many questions one process answers at once; each holds its request until answered, so one more is refused
    # with 503 before it writes anything (docs/adr/0009).
    question_workers: int = field(default_factory=lambda: int(_env("CW_QUESTION_WORKERS", "4")))
    # How many of one user's questions are answered at once; below CW_QUESTION_WORKERS, so one user cannot take
    # every slot. One more answers 429 own_questions_under_way before it writes anything.
    # Unset or empty: half the question slots, rounded down, and at least 1 (2 for the default 4).
    questions_per_user_setting: int | None = field(
        default_factory=lambda: int(v) if (v := _env("CW_QUESTIONS_PER_USER", "")) else None
    )
    # Connections each pool keeps beyond one per question and step, for status reads, handoffs and session checks.
    spare_connections: int = field(default_factory=lambda: int(_env("CW_DB_SPARE_CONNECTIONS", "4")))
    # The letter dispatcher (casewarden-dispatcher). The only sender is the local demo, which delivers nothing; it
    # must be chosen by name.
    sender: str = field(default_factory=lambda: _env("CW_SENDER", ""))
    # In the service user's own cache directory (a private tmpfs in the containers), never a shared temp directory.
    demo_outbox: str = field(default_factory=lambda: _env("CW_DEMO_OUTBOX", str(REPO / ".cache" / "demo-outbox")))
    dispatch_interval: float = field(default_factory=lambda: float(_env("CW_DISPATCH_INTERVAL_SECONDS", "5")))
    dispatch_heartbeat: str = field(
        default_factory=lambda: _env("CW_DISPATCH_HEARTBEAT", str(REPO / ".cache" / "dispatcher.alive"))
    )
    # Model-calling actions each user may make per window, across the API and the MCP server (docs/adr/0010).
    rate_limit: int = field(default_factory=lambda: int(_env("CW_RATE_LIMIT", "30")))
    rate_window_seconds: int = field(default_factory=lambda: int(_env("CW_RATE_WINDOW_SECONDS", "60")))
    step_budget: float = field(default_factory=lambda: float(_env("CW_STEP_BUDGET_SECONDS", str(STEP_BUDGET_SECONDS))))
    # Browser sessions end after this long without use, and after the lifetime whatever their use (docs/adr/0014).
    session_idle_minutes: int = field(default_factory=lambda: int(_env("CW_SESSION_IDLE_MINUTES", "30")))
    session_hours: int = field(default_factory=lambda: int(_env("CW_SESSION_HOURS", "8")))

    @property
    def questions_per_user(self) -> int:
        """One user's share of the question slots: CW_QUESTIONS_PER_USER, or half the slots, and at least 1."""
        if self.questions_per_user_setting is not None:
            return self.questions_per_user_setting
        return max(1, self.question_workers // 2)

    def check_bounds(self, steps: bool = True) -> None:
        """The deployed service's bounds (docs/adr/0009). Raises ValueError naming the setting and why: 0 would mean
        no bound at all, and one user's share must leave a question slot for someone else."""
        if self.question_workers < 2:
            raise ValueError(
                f"CW_QUESTION_WORKERS must be 2 or more, not {self.question_workers}: one user's share of the "
                "question slots has to leave a slot for someone else"
            )
        bounds = {
            "CW_QUESTIONS_PER_USER": self.questions_per_user,
            "CW_DB_SPARE_CONNECTIONS": self.spare_connections,
        }
        if steps:
            bounds["CW_STEP_WORKERS"] = self.step_workers
        for name, value in bounds.items():
            if value < 1:
                raise ValueError(f"{name} must be 1 or more, not {value}")
        if self.questions_per_user >= self.question_workers:
            raise ValueError(
                f"CW_QUESTIONS_PER_USER={self.questions_per_user} must be below "
                f"CW_QUESTION_WORKERS={self.question_workers}, so that one user cannot take every question slot"
            )

    def dsn(self, role: str) -> str:
        """Connection string for one of the database roles: postgres (admin), cw_app, cw_checkpoint, cw_dispatch."""
        password = _env("POSTGRES_PASSWORD" if role == "postgres" else f"{role.upper()}_PASSWORD")
        return make_conninfo(
            host=self.db_host,
            port=self.db_port,
            dbname=self.db_name,
            user=role,
            password=password,
            application_name="casewarden",
        )

    @property
    def agent_verify_keys(self) -> VerifyKeys:
        """The public keys agent tokens are checked with (docs/adr/0013). A service that verifies must not hold the
        signing key, so having one set is an error, not merely unused."""
        for name in ("CW_AGENT_SIGNING_KEY", "CW_AGENT_SIGNING_KEY_FILE"):
            if os.environ.get(name):
                raise SystemExit(f"{name} is set: the agent service verifies tokens and must not hold the signing key")
        try:
            return VerifyKeys.parse(_setting_or_file("CW_AGENT_VERIFY_KEYS"))
        except ValueError as e:
            raise SystemExit(f"CW_AGENT_VERIFY_KEYS: {e}") from e


def settings() -> Settings:
    return Settings()
