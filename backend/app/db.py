from sqlalchemy import Engine, create_engine

from app.config import get_settings


def sqlalchemy_url(url: str) -> str:
    """Select the psycopg3 driver for a plain postgresql:// URL."""
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url.removeprefix("postgresql://")
    return url


def make_engine(url: str | None = None) -> Engine:
    return create_engine(sqlalchemy_url(url or get_settings().database_url), pool_pre_ping=True)
