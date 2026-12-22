# syntax=docker/dockerfile:1

# --- Builder stage: install dependencies into /app/.venv without persisting caches ---
FROM python:3.12-slim AS builder

ARG INSTALL_PDF=true

ENV UV_COMPILE_BYTECODE=0 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY src/ ./src/

# uv.lock enforces strictly CPU-only PyTorch wheels (https://download.pytorch.org/whl/cpu) on Linux.
# BuildKit cache mount keeps downloaded wheels out of image layers; --no-editable bundles patent_qa into .venv.
RUN --mount=type=cache,target=/root/.cache/uv \
    if [ "$INSTALL_PDF" = "true" ]; then \
      uv sync --frozen --no-dev --no-editable --extra pdf; \
    else \
      uv sync --frozen --no-dev --no-editable; \
    fi

# --- Runtime stage: minimal python:3.12-slim without uv, caches, or duplicated chown layers ---
FROM python:3.12-slim AS runtime

ARG INSTALL_PDF=true

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH"

RUN if [ "$INSTALL_PDF" = "true" ]; then \
      apt-get update && apt-get install -y --no-install-recommends \
        libglib2.0-0 \
        libgl1 \
        libgomp1 \
      && rm -rf /var/lib/apt/lists/*; \
    fi \
    && useradd --create-home --uid 1000 --shell /usr/sbin/nologin appuser

WORKDIR /app

COPY --from=builder --chown=appuser:appuser /app/.venv /app/.venv

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

CMD ["patent-qa", "serve", "--host", "0.0.0.0", "--port", "8000"]
