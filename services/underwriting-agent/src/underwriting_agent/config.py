"""
Agent service configuration — all values sourced from environment variables.
"""

from pydantic_settings import BaseSettings


class AgentSettings(BaseSettings):
    # Runtime
    environment: str = "local"
    log_level: str = "INFO"
    service_version: str = "0.3.0"

    # Database
    database_url: str = "postgresql://underwriting:underwriting@localhost:5432/underwriting"
    database_pool_size: int = 10
    database_max_overflow: int = 5

    # Redis
    redis_url: str = "redis://localhost:6379/0"
    redis_task_queue_db: int = 1

    # OpenAI LLM (synthesis node — same vendor as the embedding model)
    openai_api_key: str = ""
    openai_model: str = "gpt-4o"
    openai_max_tokens: int = 2048

    # LangSmith
    langsmith_api_key: str = ""
    langsmith_project: str = "local-underwriting-agent"
    langchain_tracing_v2: bool = False

    # External tool base URLs (life insurance vendors)
    mib_base_url: str = "http://localhost:8003"
    mib_api_key: str = "mock-key"
    rx_check_base_url: str = "http://localhost:8003"
    rx_check_api_key: str = "mock-key"
    ofac_base_url: str = "http://localhost:8003/ofac"
    ofac_api_key: str = "mock-key"
    life_history_base_url: str = "http://localhost:8003"
    health_profile_base_url: str = "http://localhost:8003"
    financial_review_base_url: str = "http://localhost:8003"
    rules_base_url: str = "http://localhost:8003"
    retrieval_base_url: str = "http://localhost:8002"

    # LangGraph workflow tuning
    max_workflow_iterations: int = 3
    human_review_confidence_threshold: float = 0.72
    human_review_risk_score_threshold: float = 85.0
    task_queue_visibility_timeout: int = 300

    # RAG retrieval parameters
    rag_top_k_semantic: int = 20
    rag_top_k_keyword: int = 20
    rag_top_n_final: int = 8
    rag_rrf_k: int = 60

    model_config = {"env_file": ".env", "case_sensitive": False, "extra": "ignore"}


_settings: AgentSettings | None = None


def get_settings() -> AgentSettings:
    global _settings
    if _settings is None:
        _settings = AgentSettings()
    return _settings
