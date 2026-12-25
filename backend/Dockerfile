FROM python:3.12-slim

ARG PYPI_MIRROR=""

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app/backend

COPY backend/pyproject.toml backend/uv.lock ./
RUN if [ -n "$PYPI_MIRROR" ]; then \
      uv sync --frozen --no-dev --default-index "$PYPI_MIRROR"; \
    else \
      uv sync --frozen --no-dev; \
    fi

COPY backend/app ./app
COPY ai-service/app/skills /app/ai-service/app/skills
RUN mkdir -p /app/backend/runtime/uploads

EXPOSE 8000

CMD ["uv", "run", "--no-sync", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
