"""
Pydantic-settings configuration for document-ingestion.

All values are driven by environment variables. No credentials are hardcoded.
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── Runtime ───────────────────────────────────────────────────────────────
    environment: str = "local"
    log_level: str = "INFO"
    service_name: str = "document-ingestion"
    service_version: str = "0.2.0"

    # ── Database ──────────────────────────────────────────────────────────────
    database_url: str = "postgresql://underwriting:underwriting@localhost:5432/underwriting"
    database_pool_size: int = 5
    database_max_overflow: int = 3

    # ── Embedding provider ────────────────────────────────────────────────────
    # 'openai' uses the real OpenAI API; 'fake' uses deterministic hash-based
    # embeddings for local tests that don't require an API key.
    embedding_provider: str = "fake"
    openai_api_key: str = ""
    openai_embedding_model: str = "text-embedding-3-small"
    openai_embedding_dimensions: int = 1536
    openai_embedding_batch_size: int = 100

    # ── Local document store ──────────────────────────────────────────────────
    # Path scanned by /ingest/local. Relative to the working directory.
    local_docs_path: str = "data/sample_policies"

    # ── RAG retrieval ─────────────────────────────────────────────────────────
    rag_top_k_semantic: int = 20
    rag_top_k_keyword: int = 20
    rag_top_n_final: int = 8
    rag_rrf_k: int = 60


@lru_cache
def get_settings() -> Settings:
    return Settings()
