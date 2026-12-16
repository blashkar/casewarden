# The agent service, MCP server and one-shot setup share this image.
FROM ghcr.io/astral-sh/uv:0.13.16@sha256:492bbd8e3e2c99944a4c1d7b27710e89394d969552b744997797029223094c09 AS uv

FROM python:3.15-slim-bookworm@sha256:703fe652e2a2e47adbeaad9e7513221004a80f013c7c2e01a5ddccf2854c43cc
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv CW_REPO=/repo PATH=/opt/venv/bin:$PATH
WORKDIR /repo/services/agent
COPY services/agent/pyproject.toml services/agent/uv.lock services/agent/.python-version ./
RUN uv sync --locked --no-dev --no-install-project
COPY services/agent/src ./src
RUN uv sync --locked --no-dev
COPY db /repo/db
COPY corpus/generate.py /repo/corpus/generate.py
RUN useradd --system --uid 10001 casewarden && mkdir -p /repo/corpus/out /repo/.cache && chown -R casewarden /repo/corpus/out /repo/.cache
USER casewarden
