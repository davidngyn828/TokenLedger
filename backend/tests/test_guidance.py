"""Rule engine: exact boundaries and savings math on crafted profiles, then real engineers."""

import json
from datetime import date
from decimal import Decimal

import pytest

from app import guidance as g
from app.detectors.runner import run_detectors
from app.seed import ORG_ID
from app.synth import world as w
from sqlalchemy import text
from tests.conftest import CLOCK_FULL

D = Decimal
SONNET = g.TokenPrice(D("3"), D("15"), D("0.3"), D("3.75"))
OPUS = g.TokenPrice(D("5"), D("25"), D("0.5"), D("6.25"))
PRICES = {"claude-sonnet-5-5": SONNET, "claude-opus-5-5": OPUS}


def profile(**kw) -> g.EngineerProfile:
    base = dict(engineer_id="e", name="Ada", email="a@x", team="T", window_start=date(2026, 11, 21),
                window_end=date(2026, 12, 20), uses=[], seats=[], spikes=[], total_30d=D("50"),
                team_median_30d=D("40"), team_size=6, prices=PRICES)
    base.update(kw)
    return g.EngineerProfile(**base)


def token_use(model, cost, tin=0, tout=0, tcr=0, tcw=0):
    return g.ModelUse("claude_code", model, "TOKEN", "USAGE", D(cost), 1, tin, tout, tcr, tcw)


def ids(items):
    return [i.rule_id for i in items]


# ------------------------------------------------------------------ idle / low-use seats
@pytest.mark.parametrize("idle,fires", [(29, False), (30, True), (180, True)])
def test_idle_seat_threshold(idle, fires):
    items = g.evaluate(profile(seats=[g.SeatInfo("copilot", D("19"), idle, 0)]))
    assert ("IDLE_SEAT" in ids(items)) is fires
    if fires:
        assert items[0].est_savings_usd == D("19.000000") and items[0].priority == "HIGH"


@pytest.mark.parametrize("vendor,activity,fires", [("copilot", 59, True), ("copilot", 60, False),
                                                   ("cursor", 24, True), ("cursor", 25, False)])
def test_low_seat_use_floor(vendor, activity, fires):
    items = g.evaluate(profile(seats=[g.SeatInfo(vendor, D("40"), 3, activity)]))
    assert ("LOW_SEAT_USE" in ids(items)) is fires


def test_an_idle_seat_is_not_also_called_low_use():
    assert ids(g.evaluate(profile(seats=[g.SeatInfo("copilot", D("19"), 45, 0)]))) == ["IDLE_SEAT"]


# ------------------------------------------------------------------ Opus
def test_opus_heavy_savings_are_exact():
    # Opus tokens: 10M in, 2M out, 50M cache read, 1M cache write
    #   at Opus   : 50 + 50 + 25 + 6.25 = 131.25     same tokens at Sonnet: 30 + 30 + 15 + 3.75 = 78.75
    #   saving if half moves: (131.25 - 78.75) * 0.5 = 26.25
    uses = [token_use("claude-opus-5-5", "131.25", 10_000_000, 2_000_000, 50_000_000, 1_000_000),
            token_use("claude-sonnet-5-5", "20")]
    (item,) = g.evaluate(profile(uses=uses))
    assert item.rule_id == "OPUS_HEAVY" and item.est_savings_usd == D("26.250000")
    assert item.evidence["same_tokens_on_sonnet_usd"] == D("78.750000")
    assert item.evidence["opus_share"] == D("0.8678")


@pytest.mark.parametrize("opus,sonnet", [("131.25", "200"), ("99.99", "0"), ("40", "0")])
def test_opus_rule_stays_quiet_when_opus_is_minor_or_small(opus, sonnet):
    uses = [token_use("claude-opus-5-5", opus, 1_000_000), token_use("claude-sonnet-5-5", sonnet)]
    assert "OPUS_HEAVY" not in ids(g.evaluate(profile(uses=uses)))


# ------------------------------------------------------------------ cache, pool, spike, top spender
def test_low_cache_reuse_savings_are_exact():
    # prompt = 6M input + 1M cached = 7M; target 70% cached = 4.9M; shift 3.9M tokens x ($3 - $0.30)/M = 10.53
    uses = [token_use("claude-sonnet-5-5", "30", tin=6_000_000, tcr=1_000_000)]
    (item,) = g.evaluate(profile(uses=uses))
    assert item.rule_id == "LOW_CACHE_REUSE" and item.est_savings_usd == D("10.530000") and item.priority == "LOW"


def test_good_cache_reuse_and_tiny_volumes_are_ignored():
    assert not g.evaluate(profile(uses=[token_use("claude-sonnet-5-5", "30", tin=6_000_000, tcr=30_000_000)]))
    assert not g.evaluate(profile(uses=[token_use("claude-sonnet-5-5", "3", tin=4_000_000, tcr=0)]))


@pytest.mark.parametrize("cost,fires", [("4.99", False), ("5.00", True), ("7.76", True)])
def test_pool_overage(cost, fires):
    use = g.ModelUse("cursor", "cursor-fast-request", "REQUEST", "POOL_OVERAGE", D(cost), 194)
    items = g.evaluate(profile(uses=[use]))
    assert ("POOL_OVERAGE" in ids(items)) is fires
    if fires:
        assert items[0].est_savings_usd == D(cost).quantize(D("0.000001"))


def test_spike_guidance_carries_the_alert_excess_and_wording_is_actionable():
    spike = {"period_start": "2026-12-01", "period_end": "2026-12-07", "peak_daily_usd": "663.270000",
             "baseline_daily_usd": "6.860000", "impact_usd": "3898.772617", "multiple": "96.7"}
    (item,) = g.evaluate(profile(spikes=[spike], team_median_30d=D("1000")))
    assert item.rule_id == "SPIKE_RECENT" and item.est_savings_usd == D("3898.772617")
    assert "max-turns" in item.message and "96.7x" in item.message


@pytest.mark.parametrize("total,median,team,fires", [("300", "100", 5, True), ("299", "100", 5, False),
                                                     ("300", "100", 2, False), ("90", "10", 5, False)])
def test_top_spender_needs_peers_and_real_money(total, median, team, fires):
    items = g.evaluate(profile(total_30d=D(total), team_median_30d=D(median), team_size=team))
    assert ("TOP_SPENDER" in ids(items)) is fires
    if fires:
        assert items[0].est_savings_usd == 0 and items[0].priority == "INFO"


def test_ordering_is_priority_then_savings_and_totals_are_exact():
    spike = {"period_start": "2026-12-01", "period_end": "2026-12-02", "peak_daily_usd": "10", "baseline_daily_usd": "1",
             "impact_usd": "18.5", "multiple": "10.0"}
    p = profile(spikes=[spike], seats=[g.SeatInfo("copilot", D("19"), 60, 0), g.SeatInfo("cursor", D("40"), 60, 0)],
                total_30d=D("500"), team_median_30d=D("100"))
    items = g.evaluate(p)
    assert ids(items) == ["IDLE_SEAT", "IDLE_SEAT", "SPIKE_RECENT", "TOP_SPENDER"]
    assert [i.est_savings_usd for i in items[:2]] == [D("40.000000"), D("19.000000")]  # HIGH, biggest first
    assert g.total_savings(items) == D("77.500000")
    assert g.evaluate(p) == items  # deterministic


# ------------------------------------------------------------------ real engineers
@pytest.fixture(scope="module")
def real(full, raw_dir):
    h, _ = full
    run_detectors(h.engine, w.ORG_SLUG, now=CLOCK_FULL)
    truth = json.loads((raw_dir / "truth_summary.json").read_text())["anomalies"]
    with h.engine.connect() as c:
        by_email = {r.email: r.id for r in c.execute(text("SELECT id, email FROM engineers"))}
        return h, c, truth, by_email


def prof(h, email_or_id):
    with h.engine.connect() as c:
        return g.build_profile(c, ORG_ID, email_or_id, w.WINDOW_END)


def test_runaway_engineer_is_told_about_the_spike_and_nothing_is_double_counted(real):
    h, _, truth, by = real
    p = prof(h, by[truth["runaway_opus"]["engineer"]])
    items = g.evaluate(p)
    assert ids(items) == ["SPIKE_RECENT", "TOP_SPENDER"]
    spike = items[0]
    assert spike.est_savings_usd == D(p.spikes[0]["impact_usd"]) > 3500
    normal = sum((u.cost for u in p.uses if u.category != "SEAT_FEE"), D(0))
    assert normal < p.total_30d * D("0.1")  # spike days are carved out of the normal-usage profile


def test_idle_copilot_engineer_gets_the_seat_release_suggestion(real):
    h, _, truth, by = real
    email = truth["idle_copilot_seats"]["never_activated"][0]
    items = g.evaluate(prof(h, by[email]))
    seat = next(i for i in items if i.rule_id == "IDLE_SEAT")
    assert seat.est_savings_usd == D("19.000000") and seat.evidence["vendor"] == "copilot"
    assert seat.evidence["idle_days"] >= 30


def test_active_engineers_are_not_told_to_drop_seats(real):
    h, _, truth, by = real
    idle = set(truth["idle_copilot_seats"]["emails"])
    active = [e for e in by if e not in idle and e.endswith("@acme.example") and e != truth["runaway_opus"]["engineer"]]
    flagged = [e for e in active if "IDLE_SEAT" in ids(g.evaluate(prof(h, by[e])))]
    assert flagged == []


def test_unallocated_departed_cursor_seat_shows_up_as_idle(real):
    h, *_ = real
    with h.engine.connect() as c:
        unalloc = c.execute(text("SELECT id FROM engineers WHERE is_unallocated")).scalar_one()
    items = g.evaluate(prof(h, unalloc))
    assert any(i.rule_id == "IDLE_SEAT" and i.evidence["vendor"] == "cursor" for i in items)


def test_guidance_money_is_decimal_six_places(real):
    h, _, _, by = real
    for email in list(by)[:12]:
        for item in g.evaluate(prof(h, by[email])):
            assert isinstance(item.est_savings_usd, Decimal) and item.est_savings_usd >= 0
            assert item.est_savings_usd == item.est_savings_usd.quantize(D("0.000001"))


def test_unknown_engineer_has_no_profile(real):
    h, *_ = real
    import uuid
    assert prof(h, uuid.uuid4()) is None
