"""
Async SQLAlchemy engine for document-ingestion.

Mirrors the pattern in underwriting-api/db/session.py:
  pool_pre_ping=True  — catches stale connections after credential rotation
  pool_recycle=3600   — belt-and-suspenders for 1-hour rotation window
"""

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from document_ingestion.config import get_settings


def _async_database_url(url: str) -> str:
    if url.startswith("postgresql+asyncpg://"):
        return url
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    if url.startswith("postgres://"):
        return url.replace("postgres://", "postgresql+asyncpg://", 1)
    return url


def _create_engine():  # type: ignore[no-untyped-def]
    s = get_settings()
    return create_async_engine(
        _async_database_url(s.database_url),
        pool_size=s.database_pool_size,
        max_overflow=s.database_max_overflow,
        pool_pre_ping=True,
        pool_recycle=3600,
        echo=s.environment in ("local", "dev"),
    )


engine = _create_engine()

AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


async def get_conn() -> AsyncGenerator[AsyncConnection, None]:
    """Yields a raw async connection for pgvector raw-SQL operations."""
    async with engine.connect() as conn:
        yield conn
