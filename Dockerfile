FROM python:3.12-slim AS python-base

FROM python-base AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1
WORKDIR /build
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --python /usr/local/bin/python3.12

FROM python-base AS runtime
ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp
WORKDIR /app
RUN groupadd --gid 10001 agent \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin agent
COPY --from=builder /opt/venv /opt/venv
COPY src/*.py ./src/
COPY prompts/system.md ./prompts/
COPY data/shop.sql data/courses.md data/rules.md ./data/
COPY scripts/check_sandbox.py ./scripts/
USER 10001:10001
CMD ["python", "-m", "src.cli", "--memory"]
