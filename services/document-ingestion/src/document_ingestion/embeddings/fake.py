"""
Deterministic fake embedding provider for local tests.

Generates unit vectors seeded from the SHA-256 hash of each input text.
Same text always produces the same vector — test assertions are stable
across runs, machines, and Docker rebuilds without an OpenAI API key.

Why not random vectors: non-deterministic embeddings make integration
tests fragile. A test that inserts a chunk and then searches for it
would pass or fail randomly depending on whether the fake vectors happen
to be close in cosine space. Deterministic vectors derived from text
content are close enough to signal-bearing that RRF fusion tests work
correctly.
"""

from __future__ import annotations

import hashlib
import math
import struct


class FakeEmbeddingProvider:
    dimensions = 1536

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [_hash_to_unit_vector(t, self.dimensions) for t in texts]


def _hash_to_unit_vector(text: str, dims: int) -> list[float]:
    """
    Deterministically map text → a unit vector in R^dims.

    Uses iterated SHA-256 to generate enough bytes for `dims` float32 values,
    then L2-normalises the result. The normalisation step guarantees that
    cosine similarity is well-defined (no zero-vector edge case for non-empty
    text, and we guard the empty string explicitly).
    """
    if not text.strip():
        return [0.0] * dims

    values: list[float] = []
    source = hashlib.sha256(text.encode()).digest()
    while len(values) < dims:
        source = hashlib.sha256(source).digest()
        for i in range(0, len(source) - 3, 4):
            if len(values) >= dims:
                break
            # signed int32 → [-1, 1] float
            val = struct.unpack_from(">i", source, i)[0] / (2**31 - 1)
            values.append(val)

    values = values[:dims]
    magnitude = math.sqrt(sum(v * v for v in values))
    return [v / magnitude for v in values] if magnitude > 0 else values
