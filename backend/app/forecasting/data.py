"""History loading: Decimal facts in the database -> per-scope float series for the model."""

from dataclasses import dataclass
from datetime import date

import pandas as pd
from sqlalchemy import Connection, text

SEAT = "SEAT_FEE"


@dataclass(frozen=True)
class Scope:
    scope_type: str  # ORG | VENDOR | TEAM
    scope_id: object
    label: str
    vendor_id: object | None = None
    team_id: object | None = None


@dataclass
class History:
    variable: pd.Series  # daily non-seat spend ($, float), contiguous index
    seats: dict[str, pd.Series]  # seat model code -> daily seat_days, contiguous index
    start: date
    as_of: date


def _f(x) -> float:  # the ONE place Decimal money crosses into float, for modelling only
    return float(x)


def load_frame(conn: Connection, org_id, as_of: date) -> pd.DataFrame:
    rows = conn.execute(text("""
        SELECT f.fact_date, f.vendor_id, f.team_id, m.code AS model, f.cost_category,
               sum(f.cost_usd) AS cost, sum(f.seat_days) AS seat_days
        FROM daily_spend_facts f JOIN models m ON m.id = f.model_id
        WHERE f.org_id = :o AND f.fact_date <= :a
        GROUP BY f.fact_date, f.vendor_id, f.team_id, m.code, f.cost_category"""),
        {"o": org_id, "a": as_of}).all()
    df = pd.DataFrame(rows, columns=["date", "vendor_id", "team_id", "model", "category", "cost", "seat_days"])
    df["date"] = pd.to_datetime(df["date"])
    df["cost"] = df["cost"].map(_f)
    df["seat_days"] = df["seat_days"].map(_f)
    return df


def common_as_of(conn: Connection, org_id) -> date:
    """Last day for which EVERY vendor has facts (the slowest vendor sets the pace)."""
    return conn.execute(text("""
        SELECT min(last_day) FROM (
            SELECT max(fact_date) AS last_day FROM daily_spend_facts WHERE org_id = :o GROUP BY vendor_id
        ) s"""), {"o": org_id}).scalar_one()


def scopes(conn: Connection, org_id, org_slug: str) -> list[Scope]:
    out = [Scope("ORG", org_id, f"org:{org_slug}")]
    out += [Scope("VENDOR", r.id, f"vendor:{r.code}", vendor_id=r.id)
            for r in conn.execute(text("SELECT id, code FROM vendors ORDER BY code"))]
    out += [Scope("TEAM", r.id, f"team:{r.name}", team_id=r.id)
            for r in conn.execute(text("SELECT id, name FROM teams WHERE org_id = :o ORDER BY name"),
                                  {"o": org_id})]
    return out


def history_for(df: pd.DataFrame, scope: Scope, as_of: date) -> History:
    if scope.vendor_id is not None:
        df = df[df["vendor_id"] == scope.vendor_id]
    if scope.team_id is not None:
        df = df[df["team_id"] == scope.team_id]
    if df.empty:
        raise ValueError(f"no history for {scope.label}")
    start = df["date"].min()
    idx = pd.date_range(start, pd.Timestamp(as_of), freq="D")
    var = df[df["category"] != SEAT].groupby("date")["cost"].sum().reindex(idx, fill_value=0.0)
    seat_df = df[df["category"] == SEAT]
    seats = {code: g.groupby("date")["seat_days"].sum().reindex(idx, fill_value=0.0)
             for code, g in seat_df.groupby("model")}
    return History(var, seats, start.date(), as_of)


def seat_prices(conn: Connection, as_of: date) -> dict[str, float]:
    """Seat price per month in force at the origin; future repricing is unknown by definition."""
    return {r.code: _f(r.unit_price_usd) for r in conn.execute(text("""
        SELECT m.code, p.unit_price_usd FROM model_pricing_versions p JOIN models m ON m.id = p.model_id
        WHERE m.model_kind = 'SEAT' AND p.valid_during @> CAST(:a AS date)"""), {"a": as_of})}


def seat_price_versions(conn: Connection) -> list[tuple[str, date, date | None, float]]:
    return [(r.code, r.effective_from, r.effective_to, _f(r.unit_price_usd)) for r in conn.execute(text("""
        SELECT m.code, p.effective_from, p.effective_to, p.unit_price_usd FROM model_pricing_versions p
        JOIN models m ON m.id = p.model_id WHERE m.model_kind = 'SEAT'"""))]


def price_at(versions: list[tuple[str, date, date | None, float]], day: date) -> dict[str, float]:
    """Seat prices in force on `day` (so a backtest at origin o never sees later repricing)."""
    return {c: p for c, a, b, p in versions if a <= day and (b is None or day <= b)}


def scope_total(df: pd.DataFrame, scope: Scope, start: date, end: date) -> pd.Series:
    """Actual daily total cost (all categories) for a scope, contiguous index, floats."""
    if scope.vendor_id is not None:
        df = df[df["vendor_id"] == scope.vendor_id]
    if scope.team_id is not None:
        df = df[df["team_id"] == scope.team_id]
    idx = pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq="D")
    return df.groupby("date")["cost"].sum().reindex(idx, fill_value=0.0)
