# Build from the repository root with: docker build -f cloud/Dockerfile .
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.9@sha256:d3b601f0c7b118bc1753febf7c41cc80981df678445e0254284eecf84db79a7d /uv /bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN UV_COMPILE_BYTECODE=1 UV_NO_CACHE=1 uv sync --locked --only-group cloud --no-install-project

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY cloud/dlx_cloud dlx_cloud
COPY src/dlx_tray/__init__.py dlx_tray/
COPY src/dlx_tray/contracts dlx_tray/contracts
COPY src/dlx_tray/services/__init__.py src/dlx_tray/services/term_extraction.py dlx_tray/services/
COPY src/dlx_tray/core/__init__.py src/dlx_tray/core/models.py src/dlx_tray/core/chunker.py src/dlx_tray/core/profiles.py dlx_tray/core/
ENV PYTHONUNBUFFERED=1
USER 65532:65532
CMD ["sh", "-c", "exec .venv/bin/uvicorn dlx_cloud.app:app --no-access-log --timeout-keep-alive 5 --limit-concurrency 32 --host 0.0.0.0 --port \"${PORT:-8080}\""]
