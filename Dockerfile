FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

WORKDIR /app

# Install minimal system libs needed for lxml and headless Chromium (Playwright)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

COPY pyproject.toml uv.lock* README.md LICENSE ./
COPY src/ ./src/
COPY skills/ ./skills/
COPY config/ ./config/

RUN uv sync --frozen --no-dev || uv sync --no-dev
RUN uv run playwright install --with-deps chromium

EXPOSE 9000

CMD ["uv", "run", "sunnyvale"]
