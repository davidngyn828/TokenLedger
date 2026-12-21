from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TOKENLEDGER_", env_file=".env", extra="ignore")

    # libpq-style URL (used directly by psycopg; converted for SQLAlchemy in app.db).
    database_url: str = "postgresql://tokenledger:tokenledger@localhost:5432/tokenledger"
    org_slug: str = "acme"  # single-tenant deployment: the org this API serves


@lru_cache
def get_settings() -> Settings:
    return Settings()
