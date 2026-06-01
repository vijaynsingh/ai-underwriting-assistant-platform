"""
Unit tests for embedding providers.

The FakeEmbeddingProvider is the primary focus — its determinism and
unit-vector properties are critical for integration test correctness.
No API key or network access required.
"""

from __future__ import annotations

import math

import pytest

from document_ingestion.embeddings.fake import FakeEmbeddingProvider, _hash_to_unit_vector
from document_ingestion.embeddings.factory import get_embedding_provider
from document_ingestion.config import Settings


class TestFakeEmbeddingProvider:
    def setup_method(self) -> None:
        self.provider = FakeEmbeddingProvider()

    @pytest.mark.asyncio
    async def test_returns_correct_number_of_embeddings(self) -> None:
        texts = ["first text", "second text", "third text"]
        results = await self.provider.embed_batch(texts)
        assert len(results) == 3

    @pytest.mark.asyncio
    async def test_embedding_dimension_is_1536(self) -> None:
        results = await self.provider.embed_batch(["test text"])
        assert len(results[0]) == 1536

    @pytest.mark.asyncio
    async def test_dimensions_attribute(self) -> None:
        assert self.provider.dimensions == 1536

    @pytest.mark.asyncio
    async def test_deterministic_same_text_same_vector(self) -> None:
        text = "Coverage applies to all covered autos under the policy."
        r1 = await self.provider.embed_batch([text])
        r2 = await self.provider.embed_batch([text])
        assert r1[0] == r2[0]

    @pytest.mark.asyncio
    async def test_different_texts_produce_different_vectors(self) -> None:
        r = await self.provider.embed_batch([
            "liability coverage section",
            "comprehensive deductible applies",
        ])
        assert r[0] != r[1]

    @pytest.mark.asyncio
    async def test_unit_vector_magnitude(self) -> None:
        results = await self.provider.embed_batch(["insurance policy text"])
        vec = results[0]
        magnitude = math.sqrt(sum(v * v for v in vec))
        assert abs(magnitude - 1.0) < 1e-5, f"Expected unit vector, got magnitude {magnitude}"

    @pytest.mark.asyncio
    async def test_empty_batch_returns_empty_list(self) -> None:
        results = await self.provider.embed_batch([])
        assert results == []

    @pytest.mark.asyncio
    async def test_long_text_still_produces_1536_dim(self) -> None:
        long_text = "Coverage term. " * 500
        results = await self.provider.embed_batch([long_text])
        assert len(results[0]) == 1536


class TestHashToUnitVector:
    def test_deterministic(self) -> None:
        v1 = _hash_to_unit_vector("hello", 128)
        v2 = _hash_to_unit_vector("hello", 128)
        assert v1 == v2

    def test_correct_dimension(self) -> None:
        v = _hash_to_unit_vector("test", 256)
        assert len(v) == 256

    def test_unit_magnitude(self) -> None:
        v = _hash_to_unit_vector("insurance", 64)
        mag = math.sqrt(sum(x * x for x in v))
        assert abs(mag - 1.0) < 1e-5

    def test_empty_string_returns_zeros(self) -> None:
        v = _hash_to_unit_vector("", 16)
        assert all(x == 0.0 for x in v)


class TestEmbeddingFactory:
    def test_fake_provider_returns_fake(self) -> None:
        s = Settings(embedding_provider="fake")
        provider = get_embedding_provider(s)
        assert isinstance(provider, FakeEmbeddingProvider)

    def test_unknown_provider_raises(self) -> None:
        s = Settings(embedding_provider="unknown_provider")
        with pytest.raises(ValueError, match="Unknown EMBEDDING_PROVIDER"):
            get_embedding_provider(s)

    def test_openai_without_key_raises(self) -> None:
        s = Settings(embedding_provider="openai", openai_api_key="")
        with pytest.raises(ValueError, match="OPENAI_API_KEY"):
            get_embedding_provider(s)
