"""
EmbeddingProvider protocol.

All embedding implementations satisfy this interface so the pipeline
and retrieval code are decoupled from the specific provider.
The `dimensions` class attribute lets callers verify the vector size
matches the policy_chunks.embedding column (vector(1536)).
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class EmbeddingProvider(Protocol):
    dimensions: int

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """
        Embed a list of texts.

        Returns a list of float vectors in the same order as the input.
        Raises on unrecoverable errors; the caller handles retries for
        rate limits at the pipeline level.
        """
        ...
