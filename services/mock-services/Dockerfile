# Build context: project root (set in docker-compose.yml)
FROM python:3.12-slim

WORKDIR /app

RUN pip install uv --quiet

# Place shared at /app/shared/ so "../../shared" in [tool.uv.sources] resolves
# correctly from /app/services/mock-services/
COPY shared/ /app/shared/
RUN uv pip install --system --no-cache /app/shared/

WORKDIR /app/services/mock-services
COPY services/mock-services/pyproject.toml ./
RUN uv pip install --system --no-cache .

COPY services/mock-services/src/ ./src/

ENV PYTHONPATH=/app/services/mock-services/src
ENV PYTHONUNBUFFERED=1

EXPOSE 8003

CMD ["uvicorn", "mock_services.main:app", "--host", "0.0.0.0", "--port", "8003"]
