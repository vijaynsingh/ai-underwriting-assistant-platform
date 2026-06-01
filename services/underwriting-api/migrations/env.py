"""Alembic environment configuration.

Uses a synchronous psycopg2 connection for migrations.
The application itself uses asyncpg — both drivers work against the same
PostgreSQL database; the driver choice only affects the Python connector.

DATABASE_URL must be set in the environment. The plain postgresql:// prefix
is converted to postgresql+psycopg2:// here so Alembic can connect.
"""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# ── Resolve the database URL from environment ─────────────────────────────────

def _sync_url(database_url: str) -> str:
    """Convert any postgres URL variant to a psycopg2-compatible sync URL."""
    if database_url.startswith("postgresql+asyncpg://"):
        return database_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1)
    if database_url.startswith("postgresql://"):
        return database_url.replace("postgresql://", "postgresql+psycopg2://", 1)
    if database_url.startswith("postgres://"):
        return database_url.replace("postgres://", "postgresql+psycopg2://", 1)
    return database_url  # already has a driver prefix


db_url = os.environ.get("DATABASE_URL", "")
if not db_url:
    raise RuntimeError("DATABASE_URL environment variable is required for Alembic migrations.")

config.set_main_option("sqlalchemy.url", _sync_url(db_url))

# target_metadata is None because we use raw SQL DDL (op.execute) in migrations
# rather than SQLAlchemy ORM metadata autogenerate.
target_metadata = None


# ── Migration runners ─────────────────────────────────────────────────────────

def run_migrations_offline() -> None:
    """Emit SQL to stdout without connecting to a database (for review/dry-run)."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Connect to the database and apply migrations."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
