"""
Pydantic-settings configuration for underwriting-api.

All values are read from environment variables (or .env file when ENVIRONMENT=local).
No defaults contain real credentials — placeholders only.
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
    service_name: str = "underwriting-api"
    service_version: str = "0.4.0"

    # ── Database ──────────────────────────────────────────────────────────────
    database_url: str = "postgresql://underwriting:underwriting@localhost:5432/underwriting"
    database_pool_size: int = 10
    database_max_overflow: int = 5

    # ── Redis ─────────────────────────────────────────────────────────────────
    redis_url: str = "redis://localhost:6379/0"
    redis_task_queue_db: int = 1
    # Key used for RPUSH/BLPOP task queue
    redis_task_queue_key: str = "underwriting:task_queue"
    # Visibility timeout: how long a task is invisible after dequeue (seconds)
    task_queue_visibility_timeout: int = 300

    # ── OIDC / JWT ────────────────────────────────────────────────────────────
    okta_domain: str = ""
    okta_audience: str = "api://underwriting"
    okta_jwks_uri: str = ""
    jwt_algorithm: str = "RS256"

    # Local dev auth bypass — REJECTED unless environment == "local"
    dev_bypass_auth: bool = True
    dev_user_role: str = "underwriter"

    # ── Internal service URLs ────────────────────────────────────────────────
    # underwriting-agent: for direct dispatch fallback when Redis is unavailable
    agent_base_url: str = "http://localhost:8001"

    # ── LangSmith ────────────────────────────────────────────────────────────
    langsmith_api_key: str = ""
    langsmith_project: str = "local-underwriting-agent"
    langchain_tracing_v2: bool = False

    # ── LangGraph workflow ────────────────────────────────────────────────────
    max_workflow_iterations: int = 3
    human_review_confidence_threshold: float = 0.72
    human_review_risk_score_threshold: float = 85.0

    # ── RAG ───────────────────────────────────────────────────────────────────
    rag_top_k_semantic: int = 20
    rag_top_k_keyword: int = 20
    rag_top_n_final: int = 8
    rag_rrf_k: int = 60


@lru_cache
def get_settings() -> Settings:
    """Cached settings instance — reads env vars once at startup."""
    return Settings()
