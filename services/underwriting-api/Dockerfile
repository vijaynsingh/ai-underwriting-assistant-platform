# Build context: project root (set via docker-compose.yml build.context)
FROM python:3.12-slim

WORKDIR /app

RUN pip install uv --quiet

# ── Layer 1: shared package (rarely changes — cache this layer) ───────────────
# Place shared at /app/shared/ so the relative path "../../shared" in each
# service's pyproject.toml resolves correctly from /app/services/<service>/.
COPY shared/ /app/shared/
RUN uv pip install --system --no-cache /app/shared/

# ── Layer 2: service dependencies (changes on pyproject.toml edit) ────────────
# WORKDIR must match the monorepo layout so uv can resolve the relative path
# "../../shared" in [tool.uv.sources] → /app/shared/
WORKDIR /app/services/underwriting-api
COPY services/underwriting-api/pyproject.toml ./
RUN uv pip install --system --no-cache .

# ── Layer 3: application source + migrations (changes most often) ─────────────
COPY services/underwriting-api/src/       ./src/
COPY services/underwriting-api/migrations/ ./migrations/
COPY services/underwriting-api/alembic.ini ./

ENV PYTHONPATH=/app/services/underwriting-api/src
ENV PYTHONUNBUFFERED=1

EXPOSE 8000

# Default entrypoint: start the API server.
# The migrate service overrides this command with: alembic upgrade head
CMD ["uvicorn", "underwriting_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
