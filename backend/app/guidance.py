"""Personal engineer guidance: a transparent, deterministic rule engine (no ML, no LLM).

`build_profile` reads one engineer's last 30 days from daily_spend_facts; `evaluate` runs the rules over
that profile and returns ranked, evidence-backed suggestions. Every suggestion states the numbers it is
based on and an estimated saving per 30 days, computed with the vendor prices in force (Decimal).

Spike days are carved out of the normal-usage profile and handled only by SPIKE_RECENT, so a saving is
never counted twice and the total is a sum of disjoint items.

Rules (priority):
  IDLE_SEAT        HIGH    seat with no activity for >= 30 days                 saves the seat price
  SPIKE_RECENT     HIGH    a SPEND_SPIKE episode in the window                   saves the spike excess
  OPUS_HEAVY       MEDIUM  Opus >= 50% of Claude spend and >= $100              saves half the Opus-vs-Sonnet gap
  POOL_OVERAGE     MEDIUM  paid Cursor overage >= $5                             saves the overage
  LOW_SEAT_USE     MEDIUM  seat active but under a vendor usage floor           saves the seat price (if dropped)
  LOW_CACHE_REUSE  LOW     prompt-cache share under 50% on >= 5M input tokens   saves the repriced tokens
  TOP_SPENDER      INFO    spend >= 3x the team median (>= 3 teammates)          no saving, context only
"""

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import Connection, text

from app.detectors.common import q6

WINDOW_DAYS = 30
IDLE_DAYS = 30
OPUS_SHARE = Decimal("0.5")
OPUS_MIN_COST = Decimal("100")
OPUS_SHIFT = Decimal("0.5")  # assume half of Opus work could run on Sonnet
CACHE_FLOOR = Decimal("0.5")
CACHE_TARGET = Decimal("0.7")
CACHE_MIN_INPUT = 5_000_000
POOL_MIN_COST = Decimal("5")
TOP_MULTIPLE = Decimal("3")
LOW_USE_FLOOR = {"copilot": 60, "cursor": 25}  # interactions / requests per 30 days
PRIORITY = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, "INFO": 3}
M = Decimal(1_000_000)


@dataclass
class ModelUse:
    vendor: str
    model: str
    kind: str  # SEAT | REQUEST | TOKEN
    category: str
    cost: Decimal = Decimal(0)
    activity: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass
class SeatInfo:
    vendor: str
    monthly_price: Decimal
    idle_days: int  # days since last activity on the vendor (or since seat start if never used)
    activity_30d: int


@dataclass
class TokenPrice:
    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal


@dataclass
class EngineerProfile:
    engineer_id: object
    name: str
    email: str
    team: str
    window_start: date
    window_end: date
    uses: list[ModelUse]  # normal (non-spike) days only
    seats: list[SeatInfo]
    spikes: list[dict]  # SPEND_SPIKE alert details overlapping the window
    total_30d: Decimal  # all spend incl. spike days
    team_median_30d: Decimal | None
    team_size: int
    prices: dict[str, TokenPrice] = field(default_factory=dict)  # TOKEN model code -> price


@dataclass
class Guidance:
    rule_id: str
    priority: str
    title: str
    message: str
    est_savings_usd: Decimal  # per 30 days
    evidence: dict


# ------------------------------------------------------------------ rules (pure)
def _rule_idle_seat(p: EngineerProfile) -> list[Guidance]:
    return [Guidance("IDLE_SEAT", "HIGH", f"Unused {s.vendor} seat",
                     f"Your {s.vendor} seat has had no activity for {s.idle_days} days but still costs "
                     f"${s.monthly_price:,.2f}/month. Release it, or tell your lead if you need it back.",
                     q6(s.monthly_price), {"vendor": s.vendor, "idle_days": s.idle_days,
                                           "monthly_price_usd": s.monthly_price})
            for s in p.seats if s.idle_days >= IDLE_DAYS]


def _rule_low_seat_use(p: EngineerProfile) -> list[Guidance]:
    return [Guidance("LOW_SEAT_USE", "MEDIUM", f"Light {s.vendor} usage",
                     f"You made only {s.activity_30d} {s.vendor} interactions in the last 30 days against a "
                     f"${s.monthly_price:,.2f}/month seat. If another tool covers your work, the seat could go.",
                     q6(s.monthly_price), {"vendor": s.vendor, "activity_30d": s.activity_30d,
                                           "floor": LOW_USE_FLOOR[s.vendor], "monthly_price_usd": s.monthly_price})
            for s in p.seats
            if s.idle_days < IDLE_DAYS and s.vendor in LOW_USE_FLOOR and s.activity_30d < LOW_USE_FLOOR[s.vendor]]


def _rule_spike(p: EngineerProfile) -> list[Guidance]:
    out = []
    for s in p.spikes:
        impact = Decimal(s["impact_usd"])
        out.append(Guidance(
            "SPIKE_RECENT", "HIGH", "Usage spike",
            f"Between {s['period_start']} and {s['period_end']} your spend peaked at ${Decimal(s['peak_daily_usd']):,.2f}/day "
            f"({s['multiple']}x your usual ${Decimal(s['baseline_daily_usd']):,.2f}). That pattern usually means an agent "
            f"looping or a very large context. Set a max-turns or budget limit on long-running agent jobs.",
            q6(impact), {"period": [s["period_start"], s["period_end"]], "peak_daily_usd": s["peak_daily_usd"],
                         "baseline_daily_usd": s["baseline_daily_usd"], "excess_usd": s["impact_usd"]}))
    return out


def _rule_opus_heavy(p: EngineerProfile) -> list[Guidance]:
    tokens = [u for u in p.uses if u.kind == "TOKEN"]
    total = sum((u.cost for u in tokens), Decimal(0))
    opus = [u for u in tokens if "opus" in u.model]
    opus_cost = sum((u.cost for u in opus), Decimal(0))
    sonnet = next((c for c in p.prices if "sonnet" in c), None)
    if not opus or total == 0 or sonnet is None:
        return []
    share = opus_cost / total
    if share < OPUS_SHARE or opus_cost < OPUS_MIN_COST:
        return []
    sp = p.prices[sonnet]
    as_sonnet = sum(((Decimal(u.input_tokens) * sp.input + Decimal(u.output_tokens) * sp.output
                      + Decimal(u.cache_read_tokens) * sp.cache_read + Decimal(u.cache_write_tokens) * sp.cache_write) / M
                     for u in opus), Decimal(0))
    saving = max(Decimal(0), (opus_cost - as_sonnet) * OPUS_SHIFT)
    return [Guidance(
        "OPUS_HEAVY", "MEDIUM", "Opus is most of your Claude spend",
        f"Opus accounts for {share:.0%} of your Claude Code spend (${opus_cost:,.2f} in 30 days). The same tokens would cost "
        f"${as_sonnet:,.2f} on Sonnet; routine edits and exploration rarely need Opus. Shifting half of it saves about "
        f"${q6(saving):,.2f}.", q6(saving),
        {"opus_cost_usd": q6(opus_cost), "opus_share": share.quantize(Decimal("0.0001")),
         "same_tokens_on_sonnet_usd": q6(as_sonnet), "assumed_shift": OPUS_SHIFT})]


def _rule_pool_overage(p: EngineerProfile) -> list[Guidance]:
    cost = sum((u.cost for u in p.uses if u.category == "POOL_OVERAGE"), Decimal(0))
    reqs = sum((u.activity for u in p.uses if u.category == "POOL_OVERAGE"), 0)
    if cost < POOL_MIN_COST:
        return []
    return [Guidance("POOL_OVERAGE", "MEDIUM", "Paid Cursor overage requests",
                     f"{reqs:,} of your Cursor requests were billed as overage (${cost:,.2f}) after the team's included pool "
                     f"ran out. Late in the month, prefer included/slow models or batch work into fewer requests.",
                     q6(cost), {"overage_requests": reqs, "overage_usd": q6(cost)})]


def _rule_cache(p: EngineerProfile) -> list[Guidance]:
    out = []
    for u in p.uses:
        if u.kind != "TOKEN" or u.model not in p.prices:
            continue
        prompt = u.input_tokens + u.cache_read_tokens
        if u.input_tokens < CACHE_MIN_INPUT or prompt == 0:
            continue
        share = Decimal(u.cache_read_tokens) / Decimal(prompt)
        if share >= CACHE_FLOOR:
            continue
        shift = max(Decimal(0), CACHE_TARGET * prompt - u.cache_read_tokens)
        pr = p.prices[u.model]
        saving = shift * (pr.input - pr.cache_read) / M
        out.append(Guidance("LOW_CACHE_REUSE", "LOW", f"Low prompt-cache reuse on {u.model}",
                            f"Only {share:.0%} of your {u.model} prompt tokens were served from cache. Keeping a stable "
                            f"system prompt/context prefix across turns would move more of them to the cheaper cached rate.",
                            q6(saving), {"model": u.model, "cache_share": share.quantize(Decimal("0.0001")),
                                         "target_share": CACHE_TARGET}))
    return out


def _rule_top_spender(p: EngineerProfile) -> list[Guidance]:
    if p.team_median_30d is None or p.team_size < 3 or p.team_median_30d <= 0:
        return []
    multiple = p.total_30d / p.team_median_30d
    if multiple < TOP_MULTIPLE or p.total_30d < 100:
        return []
    return [Guidance("TOP_SPENDER", "INFO", "High spend relative to your team",
                     f"Your 30-day AI spend (${p.total_30d:,.2f}) is {multiple:.1f}x your team's median "
                     f"(${p.team_median_30d:,.2f}). That is not wrong on its own; it is context for the items above.",
                     Decimal(0), {"total_30d_usd": p.total_30d, "team_median_30d_usd": p.team_median_30d,
                                  "multiple": multiple.quantize(Decimal("0.1"))})]


RULES = (_rule_idle_seat, _rule_spike, _rule_opus_heavy, _rule_pool_overage, _rule_low_seat_use, _rule_cache,
         _rule_top_spender)


def evaluate(profile: EngineerProfile) -> list[Guidance]:
    items = [g for rule in RULES for g in rule(profile)]
    return sorted(items, key=lambda g: (PRIORITY[g.priority], -g.est_savings_usd, g.rule_id))


def total_savings(items: list[Guidance]) -> Decimal:
    return q6(sum((g.est_savings_usd for g in items), Decimal(0)))


# ------------------------------------------------------------------ profile loading
def build_profile(conn: Connection, org_id, engineer_id, as_of: date) -> EngineerProfile | None:
    eng = conn.execute(text("""
        SELECT e.id, e.display_name, e.email, e.team_id, t.name AS team FROM engineers e
        JOIN teams t ON t.id = e.team_id WHERE e.id = :e AND e.org_id = :o"""), {"e": engineer_id, "o": org_id}).one_or_none()
    if eng is None:
        return None
    start = as_of - timedelta(days=WINDOW_DAYS - 1)
    spikes = [dict(r.detail, period_start=r.period_start.isoformat(), period_end=r.period_end.isoformat(),
                   impact_usd=str(r.estimated_impact_usd), peak_daily_usd=r.detail["peak_daily_usd"],
                   multiple=r.detail["multiple_of_baseline"])
              for r in conn.execute(text("""
                  SELECT detail, period_start, period_end, estimated_impact_usd FROM alerts
                  WHERE org_id = :o AND engineer_id = :e AND detector = 'SPEND_SPIKE'
                    AND period_end >= :s AND period_start <= :a ORDER BY period_start"""),
                                    {"o": org_id, "e": engineer_id, "s": start, "a": as_of})]
    spike_days = [(date.fromisoformat(s["period_start"]), date.fromisoformat(s["period_end"])) for s in spikes]
    uses = [ModelUse(r.vendor, r.model, r.kind, r.category, r.cost, r.activity, r.tin, r.tout, r.tcr, r.tcw)
            for r in conn.execute(text("""
                SELECT v.code AS vendor, m.code AS model, m.model_kind AS kind, f.cost_category AS category,
                       sum(f.cost_usd) AS cost, sum(f.activity_count)::bigint AS activity,
                       sum(f.input_tokens)::bigint AS tin, sum(f.output_tokens)::bigint AS tout,
                       sum(f.cache_read_tokens)::bigint AS tcr, sum(f.cache_write_tokens)::bigint AS tcw
                FROM daily_spend_facts f JOIN vendors v ON v.id = f.vendor_id JOIN models m ON m.id = f.model_id
                WHERE f.org_id = :o AND f.engineer_id = :e AND f.fact_date BETWEEN :s AND :a
                  AND NOT (f.cost_category <> 'SEAT_FEE' AND EXISTS (
                        SELECT 1 FROM unnest(CAST(:sp_start AS date[]), CAST(:sp_end AS date[])) AS x(a, b)
                        WHERE f.fact_date BETWEEN x.a AND x.b))
                GROUP BY 1, 2, 3, 4"""),
                                  {"o": org_id, "e": engineer_id, "s": start, "a": as_of,
                                   "sp_start": [a for a, _ in spike_days], "sp_end": [b for _, b in spike_days]})]
    total = conn.execute(text("""
        SELECT COALESCE(sum(cost_usd), 0) FROM daily_spend_facts
        WHERE org_id = :o AND engineer_id = :e AND fact_date BETWEEN :s AND :a"""),
                         {"o": org_id, "e": engineer_id, "s": start, "a": as_of}).scalar_one()
    peers = [r.cost for r in conn.execute(text("""
        SELECT COALESCE(sum(f.cost_usd), 0) AS cost FROM engineers e
        LEFT JOIN daily_spend_facts f ON f.engineer_id = e.id AND f.fact_date BETWEEN :s AND :a
        WHERE e.org_id = :o AND e.team_id = :t AND NOT e.is_unallocated AND e.started_on <= :s GROUP BY e.id"""),
                                      {"o": org_id, "t": eng.team_id, "s": start, "a": as_of})]
    median = sorted(peers)[len(peers) // 2] if peers else None
    seats = _seats(conn, org_id, engineer_id, as_of, start)
    prices = {r.code: TokenPrice(r.i, r.o, r.cr, r.cw) for r in conn.execute(text("""
        SELECT m.code, p.input_per_mtok_usd AS i, p.output_per_mtok_usd AS o, p.cache_read_per_mtok_usd AS cr,
               p.cache_write_per_mtok_usd AS cw FROM model_pricing_versions p JOIN models m ON m.id = p.model_id
        WHERE m.model_kind = 'TOKEN' AND p.valid_during @> CAST(:a AS date)"""), {"a": as_of})}
    return EngineerProfile(eng.id, eng.display_name, eng.email, eng.team, start, as_of, uses, seats, spikes,
                           total, median, len(peers), prices)


def _seats(conn: Connection, org_id, engineer_id, as_of: date, start: date) -> list[SeatInfo]:
    rows = conn.execute(text("""
        WITH seat AS (
            SELECT f.vendor_id, min(f.fact_date) AS since, max(f.fact_date) AS last FROM daily_spend_facts f
            WHERE f.org_id = :o AND f.engineer_id = :e AND f.cost_category = 'SEAT_FEE' AND f.fact_date <= :a
            GROUP BY f.vendor_id)
        SELECT v.code, s.since, s.last,
               (SELECT max(fact_date) FROM daily_spend_facts a WHERE a.org_id = :o AND a.engineer_id = :e
                  AND a.vendor_id = s.vendor_id AND a.activity_count > 0 AND a.fact_date <= :a) AS last_active,
               (SELECT COALESCE(sum(activity_count), 0) FROM daily_spend_facts a WHERE a.org_id = :o
                  AND a.engineer_id = :e AND a.vendor_id = s.vendor_id AND a.fact_date BETWEEN :s AND :a) AS act,
               (SELECT p.unit_price_usd FROM model_pricing_versions p JOIN models m ON m.id = p.model_id
                  WHERE m.vendor_id = s.vendor_id AND m.model_kind = 'SEAT' AND p.valid_during @> CAST(:a AS date)) AS price
        FROM seat s JOIN vendors v ON v.id = s.vendor_id WHERE s.last >= :recent"""),
                        {"o": org_id, "e": engineer_id, "a": as_of, "s": start, "recent": as_of - timedelta(days=3)}).all()
    return [SeatInfo(r.code, r.price, (as_of - (r.last_active or r.since)).days + (0 if r.last_active else 1), int(r.act))
            for r in rows]
