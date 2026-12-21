"""The synthetic data must be deterministic and must contain every promised anomaly."""

import json
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from app.synth import world as w
from app.synth.generate import generate


def _summary(raw: Path) -> dict:
    return json.loads((raw / "truth_summary.json").read_text())


def _truth(raw: Path) -> list[dict]:
    return [json.loads(line) for line in (raw / "truth_facts.jsonl").read_text().splitlines()]


def test_generation_is_byte_for_byte_deterministic(raw_dir: Path, tmp_path: Path):
    generate(tmp_path)
    a = json.loads((raw_dir / "manifest.json").read_text())
    b = json.loads((tmp_path / "manifest.json").read_text())
    assert a == b


def test_window_is_exactly_180_utc_days(raw_dir: Path):
    dates = {r["fact_date"] for r in _truth(raw_dir)}
    expected = {(w.WINDOW_START + timedelta(days=i)).isoformat() for i in range(180)}
    assert dates == expected
    assert _summary(raw_dir)["window"]["days"] == 180


def test_truth_costs_are_exact_6dp_decimals(raw_dir: Path):
    for r in _truth(raw_dir):
        c = Decimal(r["cost_usd"])
        assert c == c.quantize(Decimal("0.000001")) and c >= 0


def test_vendor_totals_sum_to_grand_total_exactly(raw_dir: Path):
    s = _summary(raw_dir)
    assert sum(Decimal(v) for v in s["totals_usd"].values()) == Decimal(s["grand_total_usd"])
    assert sum(Decimal(r["cost_usd"]) for r in _truth(raw_dir)) == Decimal(s["grand_total_usd"])


def test_twelve_idle_copilot_seats(raw_dir: Path):
    idle = _summary(raw_dir)["anomalies"]["idle_copilot_seats"]
    assert idle["count"] == 12 and len(idle["emails"]) == 12
    window_end = date.fromisoformat(_summary(raw_dir)["window"]["end"])
    cutoff = (window_end - timedelta(days=29)).isoformat()
    recent = defaultdict(int)
    seats = set()
    for r in _truth(raw_dir):
        if r["vendor"] == "copilot" and r["engineer"] != w.UNALLOCATED:
            seats.add(r["engineer"])
            if r["fact_date"] >= cutoff:
                recent[r["engineer"]] += r["activity_count"]
    silent = {e for e in seats if recent[e] == 0}
    assert silent == set(idle["emails"])  # exactly those 12, nobody else


def test_cursor_pool_exhaustion_event(raw_dir: Path):
    cycles = _summary(raw_dir)["anomalies"]["cursor_pool_cycles"]
    exhausted = {k: v for k, v in cycles.items() if v["first_overage_date"]}
    assert list(exhausted) == ["2026-11"]  # exactly one event, in November
    nov = exhausted["2026-11"]
    assert nov["first_overage_date"].startswith("2026-11")
    assert nov["requests"] - nov["chargeable_requests"] == nov["pool_requests"]  # pool fully drained
    overage = sum(Decimal(r["cost_usd"]) for r in _truth(raw_dir) if r["cost_category"] == "POOL_OVERAGE")
    assert overage == Decimal(nov["chargeable_requests"]) * Decimal("0.04")


def test_runaway_opus_engineer_spike(raw_dir: Path):
    a = _summary(raw_dir)["anomalies"]["runaway_opus"]
    per_day = defaultdict(Decimal)
    for r in _truth(raw_dir):
        if r["engineer"] == a["engineer"] and r["vendor"] == "claude_code":
            per_day[r["fact_date"]] += Decimal(r["cost_usd"])
    baseline = Decimal(a["baseline_avg_daily_cost_usd"])
    peak = max(per_day.values())
    assert peak > 50 * baseline
    assert Decimal(a["extra_cost_usd"]) > 3000


def test_vendor_pricing_change_is_effective_dated(raw_dir: Path):
    opus = {(r["fact_date"]): r for r in _truth(raw_dir)
            if r["model"] == "claude-opus-5-5" and r["input_tokens"] > 0}
    before = w.price_for("claude-opus-5-5", w.PRICING_CHANGE_DATE - timedelta(days=1))
    after = w.price_for("claude-opus-5-5", w.PRICING_CHANGE_DATE)
    assert (before.input_mtok, after.input_mtok) == (Decimal("15.00"), Decimal("5.00"))
    assert any(d < w.PRICING_CHANGE_DATE.isoformat() for d in opus)
    assert any(d >= w.PRICING_CHANGE_DATE.isoformat() for d in opus)


def test_unattributed_usage_is_explicit_not_dropped(raw_dir: Path):
    s = _summary(raw_dir)
    assert set(s["unallocated_usd"]) == {"copilot", "cursor", "claude_code"}
    assert Decimal(s["unallocated_total_usd"]) > 0


def test_claude_code_rows_use_la_clock_across_dst(raw_dir: Path):
    offsets = set()
    for line in (raw_dir / "claude_code" / "records.jsonl").read_text().splitlines():
        row = json.loads(line)
        offsets.add(row["bucket_start"][-6:])
        assert row["billing_timezone"] == "America/Los_Angeles"
    assert offsets == {"-07:00", "-08:00"}  # PDT before 2026-11-01, PST after
