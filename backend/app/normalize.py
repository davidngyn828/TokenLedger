"""Raw vendor records -> normalized fact grains. Pure functions: no DB, no clock, no HTTP.

Rules (identical to the generator's truth rules, but implemented independently from DB prices):
  * fact_date = UTC date of the event instant (Los Angeles buckets are converted via their offset)
  * seat fee/day = monthly seat price in force that UTC day / days in that UTC month
  * token cost = tokens * price per MTok in force on the UTC fact_date / 1e6
  * Cursor: included requests cost 0 (USAGE); vendor-reported chargeable requests are POOL_OVERAGE
  * identities that map to no engineer fold into UNALLOCATED; the raw identity is kept for audit
  * costs are accumulated EXACTLY per grain; rounding happens once, at the end (ROUND_HALF_UP)
"""

import calendar
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from app.vendors.adapters import event_utc

SIX = Decimal("0.000001")
MILLION = Decimal(1_000_000)


class IngestError(RuntimeError):
    """Data we refuse to guess about (e.g. usage for a model with no price in force)."""


@dataclass(frozen=True)
class PriceVersion:
    id: object
    model_code: str
    effective_from: date
    effective_to: date | None
    unit_price: Decimal | None
    input_mtok: Decimal | None
    output_mtok: Decimal | None
    cache_read_mtok: Decimal | None
    cache_write_mtok: Decimal | None


@dataclass
class Reference:
    """Everything normalization needs to know about the org, loaded once per sync."""

    org_id: object
    vendor_id: object
    contract_id: object | None
    model_ids: dict[str, object]
    prices: list[PriceVersion]
    engineers_by_email: dict[str, tuple[object, object]]  # email -> (engineer_id, team_id)
    engineers_by_login: dict[str, tuple[object, object]]  # github login -> (engineer_id, team_id)
    unallocated: tuple[object, object]  # (engineer_id, team_id)

    def price_on(self, model_code: str, day: date) -> PriceVersion:
        hits = [p for p in self.prices if p.model_code == model_code and p.effective_from <= day
                and (p.effective_to is None or day <= p.effective_to)]
        if len(hits) != 1:
            raise IngestError(f"no unique price for {model_code} on {day} ({len(hits)} found)")
        return hits[0]


@dataclass
class Fact:
    fact_date: date
    model_code: str
    engineer_id: object
    team_id: object
    category: str
    attributed: bool
    pricing_version_id: object | None = None
    cost: Decimal = Decimal(0)
    seat_days: Decimal = Decimal(0)
    activity: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    raw_identities: set[str] = field(default_factory=set)

    @property
    def cost_usd(self) -> Decimal:
        return self.cost.quantize(SIX, rounding=ROUND_HALF_UP)


def _days_in_month(d: date) -> int:
    return calendar.monthrange(d.year, d.month)[1]


class _Grains:
    def __init__(self, ref: Reference):
        self.ref = ref
        self.facts: dict[tuple, Fact] = {}

    def get(self, d: date, model: str, who: tuple[object, object], identity: str, category: str,
            price: PriceVersion) -> Fact:
        eng_id, team_id = who
        key = (d, model, eng_id, category)
        f = self.facts.get(key)
        if f is None:
            f = self.facts[key] = Fact(d, model, eng_id, team_id, category,
                                       attributed=eng_id != self.ref.unallocated[0],
                                       pricing_version_id=price.id)
        if not f.attributed:
            f.raw_identities.add(identity)
        return f


def _resolve(ref: Reference, table: dict, identity: str | None) -> tuple[tuple[object, object], str]:
    ident = (identity or "").strip().lower()
    return table.get(ident, ref.unallocated), ident


def normalize(vendor: str, rows: list[dict], ref: Reference, start: date, end: date) -> list[Fact]:
    """Aggregate raw rows whose UTC fact_date is within [start, end] into fact grains."""
    g = _Grains(ref)
    for row in rows:
        d = event_utc(vendor, row).date()
        if not (start <= d <= end):
            continue
        if vendor == "copilot":
            _copilot(g, ref, row, d)
        elif vendor == "cursor":
            _cursor(g, ref, row, d)
        elif vendor == "claude_code":
            _claude(g, ref, row, d)
        else:
            raise KeyError(vendor)
    return sorted(g.facts.values(), key=lambda f: (f.fact_date, f.model_code, str(f.engineer_id), f.category))


def _seat_fee(f: Fact, price: PriceVersion, d: date) -> None:
    f.cost += price.unit_price / Decimal(_days_in_month(d))
    f.seat_days += 1


def _copilot(g: _Grains, ref: Reference, row: dict, d: date) -> None:
    model = "copilot-business-seat"
    price = ref.price_on(model, d)
    who, ident = _resolve(ref, ref.engineers_by_login, row["login"])
    f = g.get(d, model, who, ident, "SEAT_FEE", price)
    _seat_fee(f, price, d)
    f.activity += row["suggestions_count"] + row["chat_turns"]


def _cursor(g: _Grains, ref: Reference, row: dict, d: date) -> None:
    who, ident = _resolve(ref, ref.engineers_by_email, row["email"])
    if row["record_type"] == "member_snapshot":
        model = "cursor-business-seat"
        price = ref.price_on(model, d)
        _seat_fee(g.get(d, model, who, ident, "SEAT_FEE", price), price, d)
        return
    model = "cursor-fast-request"
    price = ref.price_on(model, d)
    charge = row["chargeable_requests"]
    g.get(d, model, who, ident, "USAGE", price).activity += row["requests"] - charge
    if charge:
        f = g.get(d, model, who, ident, "POOL_OVERAGE", price)
        f.cost += Decimal(charge) * price.unit_price
        f.activity += charge


def _claude(g: _Grains, ref: Reference, row: dict, d: date) -> None:
    model = row["model"]
    price = ref.price_on(model, d)  # price in force on the UTC fact_date, not the LA billing date
    email = row.get("user_email")
    if email and email.strip().lower() in ref.engineers_by_email:
        who, ident = _resolve(ref, ref.engineers_by_email, email)
    else:
        who, ident = ref.unallocated, (email or row["api_key_id"]).lower()
    f = g.get(d, model, who, ident, "USAGE", price)
    f.cost += (Decimal(row["input_tokens"]) * price.input_mtok
               + Decimal(row["output_tokens"]) * price.output_mtok
               + Decimal(row["cache_read_tokens"]) * price.cache_read_mtok
               + Decimal(row["cache_write_tokens"]) * price.cache_write_mtok) / MILLION
    f.activity += row["request_count"]
    f.input_tokens += row["input_tokens"]
    f.output_tokens += row["output_tokens"]
    f.cache_read_tokens += row["cache_read_tokens"]
    f.cache_write_tokens += row["cache_write_tokens"]
