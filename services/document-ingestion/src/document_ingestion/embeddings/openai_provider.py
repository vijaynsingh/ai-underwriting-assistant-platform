"""
OpenAI embedding provider (text-embedding-3-small, 1536 dims).

Retry policy per CLAUDE.md:
  - RateLimitError: 3 attempts, 60 s back-off on each retry
  - Other transient errors (5xx, timeout): 3 attempts, 2 s / 4 s back-off
  - Non-retryable errors (4xx, invalid key): re-raise immediately

Batching: texts are split into groups of `batch_size` (default 100) before
calling the API. This respects the OpenAI embeddings endpoint limit and
keeps per-request latency predictable.
"""

from __future__ import annotations

import asyncio
import logging

from openai import AsyncOpenAI, APIStatusError, RateLimitError

from document_ingestion.config import Settings

log = logging.getLogger(__name__)


class OpenAIEmbeddingProvider:
    dimensions = 1536

    def __init__(self, settings: Settings) -> None:
        self._client = AsyncOpenAI(api_key=settings.openai_api_key)
        self._model = settings.openai_embedding_model
        self._dims = settings.openai_embedding_dimensions
        self._batch_size = settings.openai_embedding_batch_size

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        results: list[list[float]] = []
        for i in range(0, len(texts), self._batch_size):
            batch = texts[i : i + self._batch_size]
            results.extend(await self._embed_with_retry(batch))
        return results

    async def _embed_with_retry(self, batch: list[str]) -> list[list[float]]:
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                response = await self._client.embeddings.create(
                    input=batch,
                    model=self._model,
                    dimensions=self._dims,
                )
                # Sort by index to guarantee order matches input
                ordered = sorted(response.data, key=lambda x: x.index)
                return [item.embedding for item in ordered]
            except RateLimitError as exc:
                last_exc = exc
                log.warning("openai_rate_limit", attempt=attempt, wait_s=60)
                await asyncio.sleep(60)
            except APIStatusError as exc:
                if exc.status_code and exc.status_code < 500:
                    raise  # 4xx errors are not transient
                last_exc = exc
                wait = 2 ** attempt * 2  # 2, 4, 8
                log.warning("openai_api_error", status=exc.status_code, attempt=attempt, wait_s=wait)
                await asyncio.sleep(wait)
            except Exception as exc:
                last_exc = exc
                if attempt == 2:
                    raise
                await asyncio.sleep(2 ** attempt * 2)

        raise RuntimeError(f"OpenAI embedding failed after 3 attempts") from last_exc
