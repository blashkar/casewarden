# The agent service, MCP server and one-shot setup share this image.
FROM ghcr.io/astral-sh/uv:0.11.25@sha256:1e3808aa9023d0980e7c15b1fa7c1ac16ff35925780cf5c459858b2d693f01a9 AS uv

FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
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
