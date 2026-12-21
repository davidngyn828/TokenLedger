from sqlalchemy import Engine, text

from app.seed import seed_reference_data
from app.synth import world as w


def _counts(engine: Engine) -> dict[str, int]:
    tables = ["organizations", "teams", "engineers", "vendors", "models", "model_pricing_versions",
              "contracts_and_pools"]
    with engine.connect() as c:
        return {t: c.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in tables}


def test_seed_is_idempotent(engine: Engine):
    first = seed_reference_data(engine)
    before = _counts(engine)
    seed_reference_data(engine)
    assert _counts(engine) == before
    assert before["engineers"] == first["engineers"] == 61  # 60 real + UNALLOCATED
    assert before["teams"] == 5  # 4 real + UNALLOCATED system team


def test_unallocated_engineer_lives_in_system_team(engine: Engine):
    seed_reference_data(engine)
    with engine.connect() as c:
        row = c.execute(text("""
            SELECT e.display_name, t.name, t.is_system FROM engineers e JOIN teams t ON t.id = e.team_id
            WHERE e.is_unallocated
        """)).one()
    assert tuple(row) == (w.UNALLOCATED, w.UNALLOCATED, True)


def test_price_in_force_matches_world_module(engine: Engine):
    """The DB pricing versions and the generator's price_for() must agree on every date."""
    seed_reference_data(engine)
    with engine.connect() as c:
        for model in ("claude-opus-5-5", "cursor-fast-request", "copilot-business-seat"):
            for day in (w.WINDOW_START, w.PRICING_CHANGE_DATE, w.WINDOW_END):
                row = c.execute(text("""
                    SELECT p.unit_price_usd, p.input_per_mtok_usd FROM model_pricing_versions p
                    JOIN models m ON m.id = p.model_id
                    WHERE m.code = :m AND p.valid_during @> CAST(:d AS date)
                """), {"m": model, "d": day}).one()
                spec = w.price_for(model, day)
                assert row.unit_price_usd == spec.unit_price and row.input_per_mtok_usd == spec.input_mtok
