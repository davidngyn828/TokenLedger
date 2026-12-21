"""Deterministic 180-day raw vendor data generator.

Outputs (all byte-for-byte reproducible for a given code version; no clocks, no global RNG):

  <out>/copilot/records.jsonl      UTC clock; one row per seat per day (seats double as activity)
  <out>/cursor/records.jsonl       UTC epoch-ms clock; member snapshots + per-user daily usage,
                                   vendor-reported pool overage ("chargeable_requests")
  <out>/claude_code/records.jsonl  America/Los_Angeles billing clock; hourly token buckets with
                                   offset-aware local timestamps (DST changes on 2026-11-01)
  <out>/manifest.json              file sizes, row counts, sha256
  <out>/truth_facts.jsonl          the exact daily_spend_facts rows a correct ingestion must produce
  <out>/truth_summary.json         vendor totals + the injected anomalies

Truth rules (what Milestone 2 ingestion must reproduce):
  * fact_date is the UTC date of the event / bucket start (Claude Code LA buckets are converted).
  * Seat fee per seat per UTC day = monthly price in force that day / days in that UTC month.
  * Token cost = tokens * price-per-MTok in force on the UTC fact_date / 1e6.
  * Cursor overage cost = chargeable_requests * per-request price; included requests cost 0.
  * Costs are summed EXACTLY per fact grain, then rounded once to 6 dp (ROUND_HALF_UP).
  * Identities that map to no engineer (contractor seats, departed Cursor user, shared CI keys)
    fold into the UNALLOCATED engineer. Cursor emails are matched case-insensitively.

Money is Decimal throughout. Floats appear only for synthetic activity volumes, never for cost.
"""

import calendar
import hashlib
import json
import random
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal as D
from pathlib import Path
from zoneinfo import ZoneInfo

from app.synth import world as w

_LA = ZoneInfo(w.LA_TZ)
_SIX = D("0.000001")
_MILLION = D(1_000_000)
_VENDOR_LAG = {v.code: v.expected_lag_hours for v in w.VENDORS}


def _rng(*parts: object) -> random.Random:
    return random.Random(":".join([str(w.SEED), *map(str, parts)]))


def _q6(x: D) -> D:
    return x.quantize(_SIX, rounding=ROUND_HALF_UP)


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _published(day_end_utc: datetime, vendor: str) -> str:
    return _iso_z(day_end_utc + timedelta(hours=_VENDOR_LAG[vendor]))


def _utc_midnight(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=UTC)


def _days_in_month(d: date) -> int:
    return calendar.monthrange(d.year, d.month)[1]


@dataclass
class _Acc:
    cost: D = D(0)
    seat_days: D = D(0)
    activity: int = 0
    tin: int = 0
    tout: int = 0
    tcr: int = 0
    tcw: int = 0


Truth = dict[tuple[date, str, str, str, str], _Acc]  # (fact_date, vendor, model, who, category)


def _acc(truth: Truth, d: date, vendor: str, model: str, who: str, category: str) -> _Acc:
    key = (d, vendor, model, who, category)
    if key not in truth:
        truth[key] = _Acc()
    return truth[key]


def _days() -> list[date]:
    return [w.WINDOW_START + timedelta(days=i) for i in range(w.WINDOW_DAYS)]


# ------------------------------------------------------------------------------- Copilot
def _gen_copilot(days: list[date], engineers: list[w.EngineerSpec], truth: Truth) -> list[dict]:
    seats: list[tuple[str, w.EngineerSpec | None]] = [(e.github_login, e) for e in engineers]
    seats += [(login, None) for login in w.COPILOT_UNMAPPED_LOGINS]
    price_model = "copilot-business-seat"
    rows: list[dict] = []
    for seat_no, (login, eng) in enumerate(seats):
        intensity = 0.4 + 1.2 * _rng("copilot-intensity", login).random()
        start = eng.started_on if eng else w.WINDOW_START
        who = eng.email if eng else w.UNALLOCATED
        last_active: datetime | None = None
        for di, d in enumerate(days):
            r = _rng("copilot", login, d.isoformat())
            draws = [r.random() for _ in range(6)]
            if d < start:
                continue
            idle = eng is not None and (
                eng.index in w.IDLE_NEVER_ACTIVATED
                or (eng.index in w.IDLE_LAST_60_DAYS and d >= w.IDLE_FROM)
            )
            growth = 1 + 0.0015 * di
            sug = acc = chat = 0
            if idle:
                pass
            elif d.weekday() < 5:
                sug = int(intensity * 140 * growth * (0.7 + 0.6 * draws[0]))
                acc = int(sug * (0.25 + 0.15 * draws[1]))
                chat = int(intensity * 8 * growth * (0.5 + draws[2]))
            elif draws[3] < 0.10:
                sug = int(intensity * 30 * draws[4])
                acc = int(sug * 0.3)
            activity = sug + chat
            if activity > 0:
                last_active = datetime(d.year, d.month, d.day, 10 + int(draws[4] * 8),
                                       int(draws[1] * 60), tzinfo=UTC)
            rows.append({
                "report_date": d.isoformat(),
                "seat_id": f"cps_{seat_no:04d}",
                "login": login,
                "suggestions_count": sug,
                "acceptances_count": acc,
                "chat_turns": chat,
                "last_activity_at": _iso_z(last_active) if last_active else None,
                "published_at": _published(_utc_midnight(d + timedelta(days=1)), "copilot"),
            })
            a = _acc(truth, d, "copilot", price_model, who, "SEAT_FEE")
            a.cost += w.price_for(price_model, d).unit_price / D(_days_in_month(d))
            a.seat_days += 1
            a.activity += activity
    rows.sort(key=lambda x: (x["report_date"], x["seat_id"]))
    return rows


# ------------------------------------------------------------------------------- Cursor
def _gen_cursor(days: list[date], engineers: list[w.EngineerSpec], truth: Truth) -> tuple[list[dict], dict]:
    members = [e for e in engineers if e.uses_cursor]
    seat_model, req_model = "cursor-business-seat", "cursor-fast-request"
    base = {e.email: 8 + 30 * _rng("cursor-intensity", e.email).random() ** 2 for e in members}
    pool_total = int(w.CURSOR_SEATS * w.CURSOR_POOL_PER_SEAT)
    rows: list[dict] = []
    cycles: dict[str, dict] = {}
    cum = 0
    cycle = ""
    for di, d in enumerate(days):
        if d.strftime("%Y-%m") != cycle:
            cycle, cum = d.strftime("%Y-%m"), 0
            cycles[cycle] = {"pool_requests": pool_total, "requests": 0, "chargeable_requests": 0,
                             "first_overage_date": None}
        pub = _published(_utc_midnight(d + timedelta(days=1)), "cursor")
        shown = lambda e: e.email.upper() if e.cursor_email_uppercased else e.email  # noqa: E731
        # seat fee rows: every member + the departed user whose seat is still billed
        for e in members:
            rows.append({"record_type": "member_snapshot", "snapshot_date": d.isoformat(),
                         "email": shown(e), "seat_status": "active", "published_at": pub})
            a = _acc(truth, d, "cursor", seat_model, e.email, "SEAT_FEE")
            a.cost += w.price_for(seat_model, d).unit_price / D(_days_in_month(d))
            a.seat_days += 1
        for email in w.CURSOR_UNMAPPED_EMAILS:
            rows.append({"record_type": "member_snapshot", "snapshot_date": d.isoformat(),
                         "email": email, "seat_status": "active", "published_at": pub})
            a = _acc(truth, d, "cursor", seat_model, w.UNALLOCATED, "SEAT_FEE")
            a.cost += w.price_for(seat_model, d).unit_price / D(_days_in_month(d))
            a.seat_days += 1
        # usage
        boost = float(w.POOL_BOOST_FACTOR) if w.POOL_BOOST_START <= d <= w.POOL_BOOST_END else 1.0
        growth = 1 + 0.0015 * di
        day_usage: list[tuple[int, w.EngineerSpec, int]] = []
        for e in members:
            r = _rng("cursor", e.email, d.isoformat())
            draws = [r.random() for _ in range(4)]
            if d.weekday() < 5:
                n = int(base[e.email] * growth * boost * (0.6 + 0.8 * draws[0]))
            elif draws[1] < 0.05:
                n = 1 + int(draws[2] * 6)
            else:
                n = 0
            if n == 0:
                continue
            ts = datetime(d.year, d.month, d.day, 13 + int(draws[3] * 8), int(draws[2] * 60), tzinfo=UTC)
            day_usage.append((int(ts.timestamp() * 1000), e, n))
        day_usage.sort(key=lambda t: (t[0], t[1].email))
        for ts_ms, e, n in day_usage:  # pool is consumed in event order across all users
            included = min(n, max(0, pool_total - cum))
            charge = n - included
            cum += n
            c = cycles[cycle]
            c["requests"] += n
            c["chargeable_requests"] += charge
            if charge and c["first_overage_date"] is None:
                c["first_overage_date"] = d.isoformat()
            rows.append({"record_type": "usage", "timestamp_ms": ts_ms, "email": shown(e),
                         "model": req_model, "requests": n, "chargeable_requests": charge,
                         "published_at": pub})
            _acc(truth, d, "cursor", req_model, e.email, "USAGE").activity += included
            if charge:
                a = _acc(truth, d, "cursor", req_model, e.email, "POOL_OVERAGE")
                a.cost += D(charge) * w.price_for(req_model, d).unit_price
                a.activity += charge
    return rows, cycles


# ------------------------------------------------------------------------------- Claude Code
_TOKEN_BASE = {"claude-sonnet-5-5": 150_000, "claude-haiku-5-5": 80_000, "claude-opus-5-5": 60_000}


def _token_row(r: random.Random, scale: float, model: str) -> dict[str, int]:
    tin = int(scale * _TOKEN_BASE[model] * (0.5 + r.random()))
    tout = int(tin * 0.15 * (0.5 + r.random()))
    return {
        "input_tokens": tin,
        "output_tokens": tout,
        "cache_read_tokens": int(tin * 8 * (0.5 + r.random())),
        "cache_write_tokens": int(tin * 0.4 * (0.5 + r.random())),
        "request_count": max(1, tout // 2500),
    }


def _token_cost(model: str, d: date, t: dict[str, int]) -> D:
    p = w.price_for(model, d)
    return (D(t["input_tokens"]) * p.input_mtok + D(t["output_tokens"]) * p.output_mtok
            + D(t["cache_read_tokens"]) * p.cache_read_mtok
            + D(t["cache_write_tokens"]) * p.cache_write_mtok) / _MILLION


def _gen_claude(days: list[date], engineers: list[w.EngineerSpec], truth: Truth) -> tuple[list[dict], dict]:
    rows: list[dict] = []
    runaway = engineers[w.RUNAWAY_ENGINEER_INDEX]
    assert runaway.uses_claude_code
    runaway_cost = D(0)
    runaway_utc_dates: set[date] = set()
    # (email|None, api_key_id, who) per identity
    identities: list[tuple[str | None, str, str, float]] = []
    for e in engineers:
        if e.uses_claude_code:
            intensity = 0.5 + _rng("cc-intensity", e.email).random()
            identities.append((e.email, f"ak_{e.index:03d}", e.email, intensity))
    for key in w.CLAUDE_UNMAPPED_KEYS:
        identities.append((None, key, w.UNALLOCATED, 0.4))
    start_of = {e.email: e.started_on for e in engineers}
    la_first, la_last = days[0] - timedelta(days=1), days[-1]

    for email, key_id, who, intensity in identities:
        buckets: dict[tuple[datetime, str], dict[str, int]] = {}

        def add(h_dt: datetime, model: str, tok: dict[str, int]) -> None:
            cur = buckets.setdefault((h_dt, model), dict.fromkeys(tok, 0))
            for k, v in tok.items():
                cur[k] += v

        d = la_first
        while d <= la_last:
            di = (d - w.WINDOW_START).days
            r = _rng("cc", key_id, d.isoformat())
            growth = 1 + 0.0015 * max(di, 0)
            if email is not None:
                first_hour = 8 + int(r.random() * 3)
                n_hours = 3 + int(r.random() * 6)
                works = (d.weekday() < 5 or r.random() < 0.04) and d >= start_of.get(email, d)
                hours = list(range(first_hour, first_hour + n_hours)) if works else []
            elif key_id == "ak_ci_main":
                hours = list(range(9, 19)) if d.weekday() < 5 else []
            else:
                hours = list(range(1, 5))
            for h in hours:
                h_dt = datetime(d.year, d.month, d.day, h, tzinfo=_LA)
                add(h_dt, "claude-sonnet-5-5", _token_row(r, intensity * growth, "claude-sonnet-5-5"))
                if r.random() < 0.35:
                    add(h_dt, "claude-haiku-5-5", _token_row(r, intensity * growth, "claude-haiku-5-5"))
                if email is not None and r.random() < 0.12:
                    add(h_dt, "claude-opus-5-5", _token_row(r, intensity * growth, "claude-opus-5-5"))
            if email == runaway.email and d in w.RUNAWAY_LA_DATES:
                for h in range(24):  # agent loop that never stops: 24h of Opus
                    rr = _rng("runaway", d.isoformat(), h)
                    tok = {
                        "input_tokens": int(1_800_000 * (0.8 + 0.4 * rr.random())),
                        "output_tokens": int(250_000 * (0.8 + 0.4 * rr.random())),
                        "cache_read_tokens": int(18_000_000 * (0.8 + 0.4 * rr.random())),
                        "cache_write_tokens": int(450_000 * (0.8 + 0.4 * rr.random())),
                        "request_count": int(120 * (0.8 + 0.4 * rr.random())),
                    }
                    h_dt = datetime(d.year, d.month, d.day, h, tzinfo=_LA)
                    add(h_dt, "claude-opus-5-5", tok)
                    utc_d = h_dt.astimezone(UTC).date()
                    runaway_cost += _token_cost("claude-opus-5-5", utc_d, tok)
                    runaway_utc_dates.add(utc_d)
            d += timedelta(days=1)

        for (h_dt, model), tok in sorted(buckets.items(), key=lambda kv: (kv[0][0].astimezone(UTC), kv[0][1])):
            utc_start = h_dt.astimezone(UTC)
            fact_date = utc_start.date()
            if not (days[0] <= fact_date <= days[-1]):
                continue  # keep the window exactly 180 UTC fact dates
            rows.append({
                "bucket_start": h_dt.isoformat(),  # local wall clock WITH offset (-07:00 / -08:00)
                "billing_date": h_dt.date().isoformat(),  # LA calendar date, as the vendor invoices
                "billing_timezone": w.LA_TZ,
                "user_email": email,
                "api_key_id": key_id,
                "model": model,
                **tok,
                "published_at": _published(utc_start + timedelta(hours=1), "claude_code"),
            })
            a = _acc(truth, fact_date, "claude_code", model, who, "USAGE")
            a.cost += _token_cost(model, fact_date, tok)
            a.activity += tok["request_count"]
            a.tin += tok["input_tokens"]
            a.tout += tok["output_tokens"]
            a.tcr += tok["cache_read_tokens"]
            a.tcw += tok["cache_write_tokens"]

    rows.sort(key=lambda x: (datetime.fromisoformat(x["bucket_start"]).astimezone(UTC),
                             x["api_key_id"], x["model"]))
    return rows, {"cost": runaway_cost, "utc_dates": sorted(runaway_utc_dates), "engineer": runaway.email}


# ------------------------------------------------------------------------------- output
def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def generate(out_dir: Path) -> dict:
    """Generate all files under out_dir and return the truth summary."""
    out_dir = Path(out_dir)
    days = _days()
    engineers = w.build_engineers()
    truth: Truth = {}

    copilot_rows = _gen_copilot(days, engineers, truth)
    cursor_rows, cursor_cycles = _gen_cursor(days, engineers, truth)
    claude_rows, runaway = _gen_claude(days, engineers, truth)

    files = {"copilot": copilot_rows, "cursor": cursor_rows, "claude_code": claude_rows}
    manifest: dict = {"seed": w.SEED, "window_start": days[0].isoformat(),
                      "window_end": days[-1].isoformat(), "files": {}}
    for vendor, rows in files.items():
        path = out_dir / vendor / "records.jsonl"
        _write_jsonl(path, rows)
        manifest["files"][f"{vendor}/records.jsonl"] = {"rows": len(rows), "sha256": _sha256(path)}

    # ---- truth facts
    truth_rows = []
    totals: dict[str, D] = defaultdict(D)
    unalloc_by_vendor: dict[str, D] = defaultdict(D)
    for (d, vendor, model, who, cat), a in sorted(truth.items(), key=lambda kv: (kv[0][0].isoformat(), *kv[0][1:])):
        cost = _q6(a.cost)
        totals[vendor] += cost
        if who == w.UNALLOCATED:
            unalloc_by_vendor[vendor] += cost
        truth_rows.append({
            "fact_date": d.isoformat(), "vendor": vendor, "model": model, "engineer": who,
            "cost_category": cat, "cost_usd": str(cost), "seat_days": str(a.seat_days.quantize(_SIX)),
            "activity_count": a.activity, "input_tokens": a.tin, "output_tokens": a.tout,
            "cache_read_tokens": a.tcr, "cache_write_tokens": a.tcw,
        })
    path = out_dir / "truth_facts.jsonl"
    _write_jsonl(path, truth_rows)
    manifest["files"]["truth_facts.jsonl"] = {"rows": len(truth_rows), "sha256": _sha256(path)}

    # ---- anomaly ground truth
    idle = [e for e in engineers if e.index in w.IDLE_ENGINEER_INDEXES]
    runaway_total_by_day: dict[date, D] = defaultdict(D)
    for (d, vendor, _m, who, _c), a in truth.items():
        if vendor == "claude_code" and who == runaway.get("engineer"):
            runaway_total_by_day[d] += a.cost
    pre = [c for d, c in runaway_total_by_day.items() if d < w.RUNAWAY_LA_DATES[0]]
    summary = {
        "window": {"start": days[0].isoformat(), "end": days[-1].isoformat(), "days": len(days)},
        "rounding_rule": "exact Decimal sum per fact grain, then quantize(0.000001, ROUND_HALF_UP)",
        "totals_usd": {k: str(v) for k, v in sorted(totals.items())},
        "grand_total_usd": str(sum(totals.values(), D(0))),
        "unallocated_usd": {k: str(v) for k, v in sorted(unalloc_by_vendor.items())},
        "unallocated_total_usd": str(sum(unalloc_by_vendor.values(), D(0))),
        "anomalies": {
            "idle_copilot_seats": {
                "count": len(idle),
                "emails": sorted(e.email for e in idle),
                "never_activated": sorted(e.email for e in engineers if e.index in w.IDLE_NEVER_ACTIVATED),
                "silent_since": w.IDLE_FROM.isoformat(),
            },
            "cursor_pool_cycles": cursor_cycles,
            "runaway_opus": {
                "engineer": runaway["engineer"],
                "la_dates": [d.isoformat() for d in w.RUNAWAY_LA_DATES],
                "utc_dates": [d.isoformat() for d in runaway["utc_dates"]],
                "extra_cost_usd": str(_q6(runaway["cost"])),
                "baseline_avg_daily_cost_usd": str(_q6(sum(pre, D(0)) / D(len(pre)))) if pre else "0.000000",
            },
            "pricing_change": {
                "model": "claude-opus-5-5",
                "effective_from": w.PRICING_CHANGE_DATE.isoformat(),
                "input_per_mtok_usd": [str(p.input_mtok) for p in w.PRICES if p.model == "claude-opus-5-5"],
            },
        },
    }
    (out_dir / "truth_summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    manifest["files"]["truth_summary.json"] = {"sha256": _sha256(out_dir / "truth_summary.json")}
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return summary
