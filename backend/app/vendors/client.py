"""Resilient paginated vendor client: honours 429 Retry-After, retries 5xx with backoff, and reports
exactly how far it got, so the caller never mistakes a partial pull for a complete one."""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime

import httpx

from app.vendors.adapters import query_window


@dataclass
class FetchResult:
    records: list[dict] = field(default_factory=list)
    pages_fetched: int = 0
    pages_failed: int = 0
    rate_limit_hits: int = 0
    retries: int = 0
    data_through: datetime | None = None  # vendor's own completeness horizon (UTC)
    complete: bool = False  # True only if pagination ran to the end
    error: str | None = None


class VendorClient:
    def __init__(
        self,
        http: httpx.Client,
        *,
        sleep: Callable[[float], None] = time.sleep,
        max_attempts: int = 4,
        max_throttles: int = 20,
        backoff_base: float = 0.5,
        page_size: int = 1000,
    ):
        self.http = http
        self.sleep = sleep
        self.max_attempts = max_attempts
        self.max_throttles = max_throttles
        self.backoff_base = backoff_base
        self.page_size = page_size

    def fetch(self, vendor: str, start: date, end: date) -> FetchResult:
        """Pull every record for the UTC fact-date window [start, end] (vendor-local params applied)."""
        v_start, v_end = query_window(vendor, start, end)
        out = FetchResult()
        cursor: str | None = None
        while True:
            params = {"start": v_start.isoformat(), "end": v_end.isoformat(), "page_size": self.page_size}
            if cursor is not None:
                params["cursor"] = cursor
            body = self._get_page(vendor, params, out)
            if body is None:
                out.pages_failed += 1
                return out
            out.pages_fetched += 1
            out.records.extend(body["records"])
            out.data_through = datetime.fromisoformat(body["data_through"].replace("Z", "+00:00"))
            cursor = body["next_cursor"]
            if cursor is None:
                out.complete = True
                return out

    def _get_page(self, vendor: str, params: dict, out: FetchResult) -> dict | None:
        attempts = throttles = 0
        while True:
            try:
                resp = self.http.get(f"/{vendor}/records", params=params)
            except httpx.TransportError as exc:
                resp, failure = None, f"transport error: {exc}"
            else:
                if resp.status_code == 200:
                    return resp.json()
                if resp.status_code == 429:
                    out.rate_limit_hits += 1
                    throttles += 1
                    if throttles > self.max_throttles:
                        out.error = "rate limited too many times"
                        return None
                    self.sleep(float(resp.headers.get("Retry-After", "1")))
                    continue
                if resp.status_code < 500:
                    out.error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                    return None  # client errors are not retryable
                failure = f"HTTP {resp.status_code}"
            attempts += 1
            if attempts >= self.max_attempts:
                out.error = f"{failure} after {attempts} attempts"
                return None
            out.retries += 1
            self.sleep(self.backoff_base * 2 ** (attempts - 1))
