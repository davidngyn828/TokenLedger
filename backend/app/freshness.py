"""Re-export: freshness is computed by app.health (kept so API code has one stable import)."""

from app.health import get_data_freshness

__all__ = ["get_data_freshness"]
