"""
Async SQLAlchemy engine for the underwriting-agent service.

The DATABASE_URL env var uses a plain postgresql:// prefix (shared across services).
This module converts it to the asyncpg driver prefix at instantiation time.

pool_pre_ping + pool_recycle are set for AWS Secrets Manager rotation compatibility:
connections are validated before use and recycled within 1 hour, so stale connections
don't outlive a secret rotation window.
"""

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from underwriting_agent.config import AgentSettings


def make_engine(settings: AgentSettings) -> AsyncEngine:
    url = settings.database_url
    # Convert plain postgresql:// → postgresql+asyncpg://
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    elif url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+asyncpg://", 1)

    return create_async_engine(
        url,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_pre_ping=True,   # validates connection before use
        pool_recycle=3600,    # recycles connections after 1 hour
        echo=(settings.environment == "local"),
    )
