"""Idempotent, timezone-aware vendor ingestion.

sync_vendor() pulls a UTC fact_date window from one vendor, normalizes it, and atomically replaces
that vendor's facts for the days it can PROVE are complete. Re-running any window is safe.

Completeness rule (why partial data can never corrupt a good day):
    complete_through = min(vendor's own data_through,
                           start of the UTC day of the last record received, if pagination broke)
    only fact_dates d with end-of-day(d) <= complete_through are written.
Everything later is left untouched and picked up by a later run.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Connection, Engine, text

from app.normalize import Fact, IngestError, PriceVersion, Reference, normalize
from app.vendors.adapters import event_utc, natural_key
from app.vendors.client import FetchResult, VendorClient


@dataclass
class SyncOutcome:
    run_id: UUID
    status: str  # SUCCEEDED | PARTIAL | FAILED
    committed_from: date | None
    committed_to: date | None
    facts_written: int
    complete_through: datetime | None
    fetch: FetchResult | None
    error: str | None = None


def load_reference(conn: Connection, org_slug: str, vendor_code: str) -> Reference:
    org_id = conn.execute(text("SELECT id FROM organizations WHERE slug = :s"), {"s": org_slug}).scalar_one()
    vendor_id = conn.execute(text("SELECT id FROM vendors WHERE code = :c"), {"c": vendor_code}).scalar_one()
    models = {r.code: r.id for r in conn.execute(
        text("SELECT id, code FROM models WHERE vendor_id = :v"), {"v": vendor_id})}
    prices = [PriceVersion(r.id, r.code, r.effective_from, r.effective_to, r.unit_price_usd,
                           r.input_per_mtok_usd, r.output_per_mtok_usd, r.cache_read_per_mtok_usd,
                           r.cache_write_per_mtok_usd)
              for r in conn.execute(text("""
                  SELECT p.*, m.code FROM model_pricing_versions p JOIN models m ON m.id = p.model_id
                  WHERE m.vendor_id = :v"""), {"v": vendor_id})]
    by_email, by_login, unalloc = {}, {}, None
    for r in conn.execute(text(
            "SELECT id, team_id, email, github_login, is_unallocated FROM engineers WHERE org_id = :o"),
            {"o": org_id}):
        if r.is_unallocated:
            unalloc = (r.id, r.team_id)
            continue
        by_email[r.email] = (r.id, r.team_id)
        if r.github_login:
            by_login[r.github_login] = (r.id, r.team_id)
    if unalloc is None:
        raise IngestError("org has no UNALLOCATED engineer; run the seed")
    contract = conn.execute(text("""
        SELECT id FROM contracts_and_pools WHERE org_id = :o AND vendor_id = :v
        ORDER BY starts_on DESC LIMIT 1"""), {"o": org_id, "v": vendor_id}).scalar()
    return Reference(org_id, vendor_id, contract, models, prices, by_email, by_login, unalloc)


def _complete_through(fetch: FetchResult, rows: list[dict], vendor: str) -> datetime | None:
    """The instant up to which this pull is provably complete."""
    ct = fetch.data_through
    if ct is None:
        return None
    if not fetch.complete and rows:
        last = max(event_utc(vendor, r) for r in rows)
        ct = min(ct, datetime.combine(last.date(), datetime.min.time(), UTC))  # last day may be cut off
    elif not fetch.complete:
        return None
    return ct


def _insert_run(engine: Engine, ref: Reference, start: date, end: date, trigger: str, now: datetime) -> UUID:
    with engine.begin() as c:
        return c.execute(text("""
            INSERT INTO sync_runs (org_id, vendor_id, trigger, status, window_start, window_end, started_at)
            VALUES (:o, :v, :t, 'RUNNING', :s, :e, :now) RETURNING id"""),
            {"o": ref.org_id, "v": ref.vendor_id, "t": trigger, "s": start, "e": end, "now": now}).scalar_one()


def _finish_run(engine: Engine, run_id: UUID, now: datetime, status: str, fetch: FetchResult | None,
                upserted: int, watermark: datetime | None, error: str | None) -> None:
    f = fetch or FetchResult()
    with engine.begin() as c:
        c.execute(text("""
            UPDATE sync_runs SET status = :st, finished_at = :now, pages_fetched = :pf, pages_failed = :pfail,
                records_fetched = :rf, records_upserted = :ru, rate_limit_hits = :rl, retries = :rt,
                vendor_watermark = :wm, error_message = :err
            WHERE id = :id"""),
            {"st": status, "now": now, "pf": f.pages_fetched, "pfail": f.pages_failed,
             "rf": len(f.records), "ru": upserted, "rl": f.rate_limit_hits, "rt": f.retries,
             "wm": watermark, "err": error, "id": run_id})


_INSERT_FACT = text("""
    INSERT INTO daily_spend_facts
        (org_id, fact_date, vendor_id, model_id, team_id, engineer_id, contract_id, pricing_version_id,
         cost_category, cost_usd, seat_days, activity_count, input_tokens, output_tokens,
         cache_read_tokens, cache_write_tokens, attribution_status, raw_identities, sync_run_id)
    VALUES (:org_id, :fact_date, :vendor_id, :model_id, :team_id, :engineer_id, :contract_id,
            :pricing_version_id, :category, :cost, :seat_days, :activity, :tin, :tout, :tcr, :tcw,
            :status, :identities, :run_id)
    ON CONFLICT ON CONSTRAINT daily_spend_facts_grain DO UPDATE SET
        cost_usd = EXCLUDED.cost_usd, seat_days = EXCLUDED.seat_days, activity_count = EXCLUDED.activity_count,
        input_tokens = EXCLUDED.input_tokens, output_tokens = EXCLUDED.output_tokens,
        cache_read_tokens = EXCLUDED.cache_read_tokens, cache_write_tokens = EXCLUDED.cache_write_tokens,
        raw_identities = EXCLUDED.raw_identities, pricing_version_id = EXCLUDED.pricing_version_id,
        contract_id = EXCLUDED.contract_id, sync_run_id = EXCLUDED.sync_run_id, updated_at = now()
""")


def _replace_facts(conn: Connection, ref: Reference, facts: list[Fact], start: date, end: date,
                   run_id: UUID) -> None:
    """One transaction: clear the vendor's committed days, write the recomputed grains."""
    conn.execute(text("""
        DELETE FROM daily_spend_facts
        WHERE org_id = :o AND vendor_id = :v AND fact_date BETWEEN :s AND :e"""),
        {"o": ref.org_id, "v": ref.vendor_id, "s": start, "e": end})
    if facts:
        conn.execute(_INSERT_FACT, [{
            "org_id": ref.org_id, "fact_date": f.fact_date, "vendor_id": ref.vendor_id,
            "model_id": ref.model_ids[f.model_code], "team_id": f.team_id, "engineer_id": f.engineer_id,
            "contract_id": ref.contract_id, "pricing_version_id": f.pricing_version_id,
            "category": f.category, "cost": f.cost_usd, "seat_days": f.seat_days.quantize(Decimal("0.000001")),
            "activity": f.activity, "tin": f.input_tokens, "tout": f.output_tokens,
            "tcr": f.cache_read_tokens, "tcw": f.cache_write_tokens,
            "status": "ATTRIBUTED" if f.attributed else "UNALLOCATED",
            "identities": sorted(f.raw_identities), "run_id": run_id,
        } for f in facts])


def sync_vendor(
    engine: Engine,
    client: VendorClient,
    *,
    org_slug: str,
    vendor: str,
    start: date,
    end: date,
    now: datetime,
    trigger: str = "MANUAL",
) -> SyncOutcome:
    with engine.connect() as c:
        ref = load_reference(c, org_slug, vendor)
    run_id = _insert_run(engine, ref, start, end, trigger, now)
    fetch: FetchResult | None = None
    try:
        fetch = client.fetch(vendor, start, end)
        seen, rows = set(), []
        for r in fetch.records:  # a flaky pager may re-send rows: drop exact repeats
            k = natural_key(vendor, r)
            if k not in seen:
                seen.add(k)
                rows.append(r)
        ct = _complete_through(fetch, rows, vendor)
        if ct is None:
            status = "FAILED"
            _finish_run(engine, run_id, now, status, fetch, 0, None, fetch.error or "no data received")
            return SyncOutcome(run_id, status, None, None, 0, None, fetch, fetch.error)

        commit_to = min(end, ct.date() - timedelta(days=1))  # last UTC day fully behind the horizon
        if commit_to < start:
            status = "SUCCEEDED" if fetch.complete else "FAILED"
            _finish_run(engine, run_id, now, status, fetch, 0, ct, fetch.error)
            return SyncOutcome(run_id, status, None, None, 0, ct, fetch, fetch.error)

        facts = normalize(vendor, rows, ref, start, commit_to)
        with engine.begin() as c:
            _replace_facts(c, ref, facts, start, commit_to, run_id)
        status = "SUCCEEDED" if fetch.complete else "PARTIAL"
        _finish_run(engine, run_id, now, status, fetch, len(facts), ct, fetch.error)
        return SyncOutcome(run_id, status, start, commit_to, len(facts), ct, fetch, fetch.error)
    except Exception as exc:  # noqa: BLE001 - recorded on the run, then surfaced to the caller
        _finish_run(engine, run_id, now, "FAILED", fetch, 0, None, f"{type(exc).__name__}: {exc}")
        raise
