"""
Embedding provider factory.

Reads EMBEDDING_PROVIDER from settings and returns the appropriate
implementation. Adding a new provider requires only a new branch here —
the rest of the pipeline is unaffected.
"""

from __future__ import annotations

from document_ingestion.config import Settings, get_settings
from document_ingestion.embeddings.base import EmbeddingProvider


def get_embedding_provider(settings: Settings | None = None) -> EmbeddingProvider:
    s = settings or get_settings()
    provider = s.embedding_provider.lower()

    if provider == "fake":
        from document_ingestion.embeddings.fake import FakeEmbeddingProvider
        return FakeEmbeddingProvider()

    if provider == "openai":
        if not s.openai_api_key:
            raise ValueError(
                "EMBEDDING_PROVIDER=openai requires OPENAI_API_KEY to be set"
            )
        from document_ingestion.embeddings.openai_provider import OpenAIEmbeddingProvider
        return OpenAIEmbeddingProvider(s)

    raise ValueError(
        f"Unknown EMBEDDING_PROVIDER={provider!r}. Supported: 'openai', 'fake'"
    )
