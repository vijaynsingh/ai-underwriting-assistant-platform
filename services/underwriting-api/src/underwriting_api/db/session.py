"""
Async SQLAlchemy engine and session factory.

pool_pre_ping=True  — validates connections before use; catches stale connections
                      after a PostgreSQL restart or credential rotation.
pool_recycle=3600   — replaces connections older than 1 hour; belt-and-suspenders
                      for the secrets rotation scenario (Reloader handles restart,
                      pool_recycle catches any surviving stale connections).
echo               — logs SQL in local/dev environments only.
"""

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from underwriting_api.config import get_settings


def _async_database_url(url: str) -> str:
    """Converts any postgresql:// variant to the asyncpg driver URL."""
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
    """FastAPI dependency that yields a database session per request."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
