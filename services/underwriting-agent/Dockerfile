FROM python:3.12-slim

WORKDIR /app

RUN pip install uv --quiet

# Place shared at /app/shared/ so "../../shared" in [tool.uv.sources] resolves
# correctly from /app/services/underwriting-agent/
COPY shared/ /app/shared/
RUN uv pip install --system --no-cache /app/shared/

WORKDIR /app/services/underwriting-agent
COPY services/underwriting-agent/pyproject.toml ./
RUN uv pip install --system --no-cache .

COPY services/underwriting-agent/src/ ./src/

ENV PYTHONPATH=/app/services/underwriting-agent/src
ENV PYTHONUNBUFFERED=1

EXPOSE 8001

CMD ["uvicorn", "underwriting_agent.main:app", "--host", "0.0.0.0", "--port", "8001"]
