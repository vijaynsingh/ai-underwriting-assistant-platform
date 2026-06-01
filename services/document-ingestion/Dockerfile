FROM python:3.12-slim

WORKDIR /app

RUN pip install uv --quiet

# Place shared at /app/shared/ so "../../shared" in [tool.uv.sources] resolves
# correctly from /app/services/document-ingestion/
COPY shared/ /app/shared/
RUN uv pip install --system --no-cache /app/shared/

WORKDIR /app/services/document-ingestion
COPY services/document-ingestion/pyproject.toml ./
RUN uv pip install --system --no-cache .

COPY services/document-ingestion/src/ ./src/

ENV PYTHONPATH=/app/services/document-ingestion/src
ENV PYTHONUNBUFFERED=1

EXPOSE 8002

CMD ["uvicorn", "document_ingestion.main:app", "--host", "0.0.0.0", "--port", "8002"]
