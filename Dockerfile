# syntax=docker/dockerfile:1.7
# Multi-stage production Dockerfile ready for ECR / ACR / GHCR and Kubernetes (API + Worker + Monthly Billing CronJob)

FROM python:3.13-slim AS builder
WORKDIR /build
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY pyproject.toml alembic.ini ./
COPY app ./app
COPY alembic ./alembic
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install .

FROM python:3.13-slim AS runtime
LABEL org.opencontainers.image.title="modular-saas-backend" \
      org.opencontainers.image.description="Modular Enterprise Multi-Tenant SaaS Backend (Platform + Company/Branches + Composable Modules)" \
      org.opencontainers.image.source="https://github.com/sudaidoanh/modular-saas-backend"

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

RUN addgroup --system --gid 10001 appgroup \
    && adduser --system --uid 10001 --ingroup appgroup --no-create-home appuser

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY --chown=appuser:appgroup app ./app
COPY --chown=appuser:appgroup alembic.ini ./
COPY --chown=appuser:appgroup alembic ./alembic

RUN mkdir -p /app/.local_storage && chown -R appuser:appgroup /app/.local_storage
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health/live', timeout=3)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
