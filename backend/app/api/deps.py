from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Generic, TypeVar

from fastapi import Depends, HTTPException, Request
from sqlalchemy import Connection, text

from app.config import get_settings
from app.forecasting.data import common_as_of
from app.health import get_data_freshness
from app.schemas import Envelope

T = TypeVar("T")


def get_conn(request: Request) -> Iterator[Connection]:
    with request.app.state.engine.connect() as conn:
        yield conn


@dataclass
class Ctx:
    """Per-request context: one connection, one clock reading, the org this API serves."""

    conn: Connection
    now: datetime

    def __post_init__(self) -> None:
        self.org_id = self.conn.execute(text("SELECT id FROM organizations WHERE slug = :s"),
                                        {"s": get_settings().org_slug}).scalar_one()
        self._as_of: date | None = None

    @property
    def as_of(self) -> date:
        """Latest day every vendor has facts for (data date, not wall-clock date)."""
        if self._as_of is None:
            self._as_of = common_as_of(self.conn, self.org_id)
            if self._as_of is None:
                raise HTTPException(404, "no spend data has been ingested yet")
        return self._as_of

    def window(self, start: date | None, end: date | None, default_days: int = 30) -> tuple[date, date]:
        end = end or self.as_of
        start = start or end - timedelta(days=default_days - 1)
        if start > end:
            raise HTTPException(422, "start must be on or before end")
        return start, end

    def ok(self, data: T) -> Envelope[T]:
        """Every successful response goes through here, so data_freshness can never be forgotten."""
        return Envelope(data=data, data_freshness=get_data_freshness(self.conn, self.now))


def get_ctx(request: Request, conn: Connection = Depends(get_conn)) -> Ctx:
    return Ctx(conn, request.app.state.clock())
