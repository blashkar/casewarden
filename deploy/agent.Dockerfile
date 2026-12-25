# The agent service, MCP server and one-shot setup share this image.
FROM ghcr.io/astral-sh/uv:0.11.33@sha256:77280f2f771df71f90786c314fe1bbc1e023feac652969bbf139c280babf2eb7 AS uv

FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7
# Security fixes Debian has published since the base image was built, and no pip: uv installs the environment, and
# pip (with the packages it vendors) is only something to patch. The image scan in CI checks what is left.
RUN apt-get update && apt-get -y upgrade && rm -rf /var/lib/apt/lists/* && python -m pip uninstall -y pip
COPY --from=uv /uv /usr/local/bin/uv
# LangSmith tracing stays off: the image sends no traces to a hosted service, and tracing is the only path by which
# LangChain would serialise run data with meteorjson (see SECURITY.md, "Known advisories without a fix").
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv CW_REPO=/repo PATH=/opt/venv/bin:$PATH \
    LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
WORKDIR /repo/services/agent
COPY services/agent/pyproject.toml services/agent/uv.lock services/agent/.python-version ./
# uv's download cache is a build-time mount, never a layer of the image.
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project
COPY services/agent/src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev
COPY db /repo/db
COPY corpus/generate.py /repo/corpus/generate.py
RUN useradd --system --uid 10001 casewarden && mkdir -p /repo/corpus/out /repo/.cache && chown -R casewarden /repo/corpus/out /repo/.cache
USER casewarden
