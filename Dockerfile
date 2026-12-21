# syntax=docker/dockerfile:1
FROM python:3.12-slim

ARG INSTALL_PDF=true

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH="/app/.venv/bin:$PATH"

# Install minimal runtime shared libs only when CPU-only Docling PDF support is enabled
RUN if [ "$INSTALL_PDF" = "true" ]; then \
      apt-get update && apt-get install -y --no-install-recommends \
        libglib2.0-0 \
        libgl1 \
        libgomp1 \
      && rm -rf /var/lib/apt/lists/*; \
    fi

# Copy uv binary for reproducible frozen installs
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

WORKDIR /app

COPY pyproject.toml uv.lock ./
COPY src/ ./src/

# uv.lock enforces strictly CPU-only PyTorch wheels (https://download.pytorch.org/whl/cpu) on Linux
RUN if [ "$INSTALL_PDF" = "true" ]; then \
      uv sync --frozen --no-dev --extra pdf; \
    else \
      uv sync --frozen --no-dev; \
    fi

RUN useradd --create-home --uid 1000 --shell /usr/sbin/nologin appuser \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

CMD ["patent-qa", "serve", "--host", "0.0.0.0", "--port", "8000"]
