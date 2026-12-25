FROM python:3.12-slim

ARG PYPI_MIRROR=""

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app/ai-service

COPY ai-service/pyproject.toml ai-service/uv.lock ./
RUN if [ -n "$PYPI_MIRROR" ]; then \
      uv sync --frozen --no-dev --default-index "$PYPI_MIRROR"; \
    else \
      uv sync --frozen --no-dev; \
    fi

COPY ai-service/app ./app
RUN mkdir -p /app/ai-service/runtime

EXPOSE 50051

CMD ["uv", "run", "--no-sync", "python", "-m", "app.server"]
