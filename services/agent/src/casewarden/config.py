"""Settings, read from the environment (see .env.example at the repo root)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from psycopg.conninfo import make_conninfo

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
    # Model-calling actions each user may make per window, across the API and the MCP server (docs/adr/0010).
    rate_limit: int = field(default_factory=lambda: int(_env("CW_RATE_LIMIT", "30")))
    rate_window_seconds: int = field(default_factory=lambda: int(_env("CW_RATE_WINDOW_SECONDS", "60")))
    step_budget: float = field(default_factory=lambda: float(_env("CW_STEP_BUDGET_SECONDS", str(STEP_BUDGET_SECONDS))))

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
    def token_secret(self) -> str:
        secret = _env("CW_TOKEN_SECRET")
        if len(secret) < 32:
            raise SystemExit("CW_TOKEN_SECRET must be at least 32 characters")
        return secret


def settings() -> Settings:
    return Settings()
