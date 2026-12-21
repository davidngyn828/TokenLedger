"""The synthetic world: org, teams, engineers, vendors, models, prices, contracts, anomalies.

Single source of truth shared by the raw-data generator (app.synth.generate) and the reference
data loader (app.seed). Everything here is a pure constant or a pure function: no clocks, no
global RNG. Prices are illustrative synthetic prices, not real vendor price lists.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal as D
from uuid import NAMESPACE_URL, UUID, uuid5

# ---------------------------------------------------------------- window & determinism
SEED = 20260624
WINDOW_DAYS = 180
WINDOW_END = date(2026, 12, 20)
WINDOW_START = WINDOW_END - timedelta(days=WINDOW_DAYS - 1)  # 2026-06-24

_NS = uuid5(NAMESPACE_URL, "https://tokenledger.local/seed/v1")


def uid(*parts: str) -> UUID:
    """Deterministic UUID so seeding is idempotent and facts can be diffed against truth."""
    return uuid5(_NS, "/".join(parts))


ORG_SLUG = "acme"
ORG_NAME = "Acme Robotics"
UNALLOCATED = "UNALLOCATED"
UNALLOCATED_EMAIL = "unallocated@tokenledger.invalid"

# ---------------------------------------------------------------- anomalies (ground truth)
PRICING_CHANGE_DATE = date(2026, 10, 15)  # Opus repriced (UTC fact_date basis)
POOL_BOOST_START = date(2026, 11, 8)  # Cursor "agent mode" usage surge -> pool exhaustion in Nov
POOL_BOOST_END = date(2026, 11, 30)
POOL_BOOST_FACTOR = D("1.9")
RUNAWAY_ENGINEER_INDEX = 13
RUNAWAY_LA_DATES = [date(2026, 12, 1) + timedelta(days=i) for i in range(6)]  # Dec 1-6, LA dates
IDLE_NEVER_ACTIVATED = [3, 8, 11, 15]  # Copilot seats with no activity for the whole window
IDLE_LAST_60_DAYS = [19, 22, 27, 31, 36, 40, 45, 49]  # active earlier, silent for last 60 days
IDLE_FROM = WINDOW_END - timedelta(days=59)
IDLE_ENGINEER_INDEXES = IDLE_NEVER_ACTIVATED + IDLE_LAST_60_DAYS  # 12 seats

# ---------------------------------------------------------------- teams & engineers
TEAMS = [  # (name, size, monthly_budget_usd)
    ("Platform", 16, D("3500")),
    ("Product", 18, D("3500")),
    ("Data", 14, D("3000")),
    ("Mobile", 12, D("2500")),
]
_FIRST = ["Ada", "Ben", "Chloe", "Dev", "Elena", "Femi", "Gus", "Hana", "Ivan", "June",
          "Kofi", "Lena", "Mateo", "Nadia", "Omar", "Priya", "Quinn", "Rosa", "Sam", "Tara"]
_LAST = ["Alvarez", "Brooks", "Chen", "Dubois", "Evans", "Fischer", "Gupta", "Haddad", "Ito",
         "Jensen", "Khan", "Lopez", "Meyer", "Nakamura", "Okafor", "Petrov", "Quaid", "Rossi",
         "Silva", "Tanaka"]
NEW_HIRE_OFFSETS = {54: 30, 55: 45, 56: 60, 57: 75, 58: 95, 59: 110}  # engineer index -> day offset
PRE_WINDOW_START = date(2024, 1, 1)


@dataclass(frozen=True)
class EngineerSpec:
    index: int
    display_name: str
    email: str
    github_login: str
    team: str
    started_on: date
    uses_cursor: bool
    uses_claude_code: bool
    cursor_email_uppercased: bool  # vendor-side identity-casing chaos


def build_engineers() -> list[EngineerSpec]:
    team_of: list[str] = [name for name, size, _ in TEAMS for _ in range(size)]
    out: list[EngineerSpec] = []
    for i, team in enumerate(team_of):
        first = _FIRST[i % 20]
        last = _LAST[(7 * i + 3 * (i // 20)) % 20]
        offset = NEW_HIRE_OFFSETS.get(i)
        out.append(
            EngineerSpec(
                index=i,
                display_name=f"{first} {last}",
                email=f"{first}.{last}@acme.example".lower(),
                github_login=f"{first}-{last}".lower(),
                team=team,
                started_on=WINDOW_START + timedelta(days=offset)
                if offset is not None
                else PRE_WINDOW_START + timedelta(days=i * 11),
                uses_cursor=i % 2 == 0 and i < 54,
                uses_claude_code=i % 5 in (0, 1, 3),
                cursor_email_uppercased=i in (4, 20),
            )
        )
    assert len({e.email for e in out}) == len(out) and len({e.github_login for e in out}) == len(out)
    return out


# Vendor-side identities that map to no engineer -> must land on UNALLOCATED.
COPILOT_UNMAPPED_LOGINS = ["contractor-a", "contractor-b"]
CURSOR_UNMAPPED_EMAILS = ["former.employee@acme.example"]  # departed, seat still billed
CLAUDE_UNMAPPED_KEYS = ["ak_ci_main", "ak_ci_nightly"]  # shared CI API keys, no owner

# ---------------------------------------------------------------- vendors, models, prices
LA_TZ = "America/Los_Angeles"


@dataclass(frozen=True)
class VendorSpec:
    code: str
    display_name: str
    billing_model: str
    billing_timezone: str
    expected_lag_hours: int
    stale_after_hours: int
    failed_after_consecutive_failures: int


VENDORS = [
    VendorSpec("copilot", "GitHub Copilot", "SEAT", "UTC", 48, 24, 3),
    VendorSpec("cursor", "Cursor", "SEAT_WITH_POOL", "UTC", 24, 24, 3),
    VendorSpec("claude_code", "Claude Code", "USAGE", LA_TZ, 12, 24, 3),
]


@dataclass(frozen=True)
class ModelSpec:
    vendor: str
    code: str
    display_name: str
    kind: str


MODELS = [
    ModelSpec("copilot", "copilot-business-seat", "Copilot Business seat", "SEAT"),
    ModelSpec("cursor", "cursor-business-seat", "Cursor Business seat", "SEAT"),
    ModelSpec("cursor", "cursor-fast-request", "Cursor fast request", "REQUEST"),
    ModelSpec("claude_code", "claude-sonnet-5-5", "Claude Sonnet 5.5", "TOKEN"),
    ModelSpec("claude_code", "claude-opus-5-5", "Claude Opus 5.5", "TOKEN"),
    ModelSpec("claude_code", "claude-haiku-5-5", "Claude Haiku 5.5", "TOKEN"),
]
MODEL_VENDOR = {m.code: m.vendor for m in MODELS}


@dataclass(frozen=True)
class PriceSpec:
    model: str
    effective_from: date
    effective_to: date | None
    unit: str  # PER_SEAT_MONTH | PER_REQUEST | PER_MTOK
    unit_price: D | None = None
    input_mtok: D | None = None
    output_mtok: D | None = None
    cache_read_mtok: D | None = None
    cache_write_mtok: D | None = None
    reason: str | None = None


_EPOCH = date(2026, 1, 1)
_OLD_END = PRICING_CHANGE_DATE - timedelta(days=1)

PRICES = [
    PriceSpec("copilot-business-seat", _EPOCH, None, "PER_SEAT_MONTH", unit_price=D("19.00")),
    PriceSpec("cursor-business-seat", _EPOCH, None, "PER_SEAT_MONTH", unit_price=D("40.00")),
    PriceSpec("cursor-fast-request", _EPOCH, None, "PER_REQUEST", unit_price=D("0.04"),
              reason="Overage rate once the pooled included requests are exhausted"),
    PriceSpec("claude-sonnet-5-5", _EPOCH, None, "PER_MTOK", input_mtok=D("3.00"),
              output_mtok=D("15.00"), cache_read_mtok=D("0.30"), cache_write_mtok=D("3.75")),
    PriceSpec("claude-haiku-5-5", _EPOCH, None, "PER_MTOK", input_mtok=D("1.00"),
              output_mtok=D("5.00"), cache_read_mtok=D("0.10"), cache_write_mtok=D("1.25")),
    PriceSpec("claude-opus-5-5", _EPOCH, _OLD_END, "PER_MTOK", input_mtok=D("15.00"),
              output_mtok=D("75.00"), cache_read_mtok=D("1.50"), cache_write_mtok=D("18.75")),
    PriceSpec("claude-opus-5-5", PRICING_CHANGE_DATE, None, "PER_MTOK", input_mtok=D("5.00"),
              output_mtok=D("25.00"), cache_read_mtok=D("0.50"), cache_write_mtok=D("6.25"),
              reason="Vendor price cut on Opus-class tokens"),
]


def price_for(model: str, on: date) -> PriceSpec:
    """The one price in force for `model` on UTC date `on` (mirrors the DB no-overlap rule)."""
    hits = [
        p for p in PRICES
        if p.model == model and p.effective_from <= on and (p.effective_to is None or on <= p.effective_to)
    ]
    assert len(hits) == 1, f"expected exactly one price for {model} on {on}, got {len(hits)}"
    return hits[0]


# ---------------------------------------------------------------- contracts
COPILOT_SEAT_COUNT = 60 + len(COPILOT_UNMAPPED_LOGINS)  # nominal; hires join during window
CURSOR_SEATS = sum(1 for e in build_engineers() if e.uses_cursor) + len(CURSOR_UNMAPPED_EMAILS)
CURSOR_POOL_PER_SEAT = D("500")  # included fast requests per seat per UTC calendar month


@dataclass(frozen=True)
class ContractSpec:
    vendor: str
    name: str
    contract_type: str
    seats_purchased: int | None
    monthly_budget_usd: D
    pool_units_per_seat: D | None = None


CONTRACTS = [
    ContractSpec("copilot", "Copilot Business 2026", "SEAT_LICENSE", COPILOT_SEAT_COUNT, D("1400")),
    ContractSpec("cursor", "Cursor Business 2026", "SEAT_WITH_POOL", CURSOR_SEATS, D("2200"),
                 pool_units_per_seat=CURSOR_POOL_PER_SEAT),
    ContractSpec("claude_code", "Claude Code API 2026", "USAGE_PAYG", None, D("9500")),
]
CONTRACT_STARTS_ON = _EPOCH
