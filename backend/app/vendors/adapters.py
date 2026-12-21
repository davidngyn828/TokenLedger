"""Vendor wire-format knowledge shared by the mock servers and the ingestion client.

Each vendor speaks its own clock:
  copilot      UTC calendar dates
  cursor       UTC calendar dates + epoch milliseconds
  claude_code  America/Los_Angeles wall clock with offsets, invoiced by LA billing_date

`native_date` is the date a vendor's own API filters on; `event_utc` is the true instant of the
record; `fact_date` (UTC date of event_utc) is what TokenLedger stores.
"""

from datetime import UTC, date, datetime, timedelta

VENDOR_CODES = ("copilot", "cursor", "claude_code")


def native_date(vendor: str, row: dict) -> date:
    """The vendor-local calendar date its API window parameters refer to."""
    if vendor == "copilot":
        return date.fromisoformat(row["report_date"])
    if vendor == "cursor":
        if row["record_type"] == "member_snapshot":
            return date.fromisoformat(row["snapshot_date"])
        return datetime.fromtimestamp(row["timestamp_ms"] / 1000, UTC).date()
    if vendor == "claude_code":
        return date.fromisoformat(row["billing_date"])  # LA calendar date
    raise KeyError(vendor)


def event_utc(vendor: str, row: dict) -> datetime:
    """The record's true instant, in UTC."""
    if vendor == "copilot":
        return datetime.combine(date.fromisoformat(row["report_date"]), datetime.min.time(), UTC)
    if vendor == "cursor":
        if row["record_type"] == "member_snapshot":
            return datetime.combine(date.fromisoformat(row["snapshot_date"]), datetime.min.time(), UTC)
        return datetime.fromtimestamp(row["timestamp_ms"] / 1000, UTC)
    if vendor == "claude_code":
        return datetime.fromisoformat(row["bucket_start"]).astimezone(UTC)  # offset-aware -> UTC
    raise KeyError(vendor)


def natural_key(vendor: str, row: dict) -> tuple:
    """Identity of a raw record, used to drop duplicates a flaky pager may re-send."""
    if vendor == "copilot":
        return (row["report_date"], row["seat_id"])
    if vendor == "cursor":
        if row["record_type"] == "member_snapshot":
            return ("member", row["snapshot_date"], row["email"].lower())
        return ("usage", row["timestamp_ms"], row["email"].lower(), row["model"])
    if vendor == "claude_code":
        return (row["bucket_start"], row["api_key_id"], row["model"])
    raise KeyError(vendor)


def query_window(vendor: str, start: date, end: date) -> tuple[date, date]:
    """Translate a UTC fact_date window into the vendor's own date parameters.

    A UTC day spans two Los Angeles calendar dates, so Claude Code needs one extra day in front.
    The result is filtered back to the exact UTC window after conversion.
    """
    if vendor == "claude_code":
        return start - timedelta(days=1), end
    return start, end
