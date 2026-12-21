"""Forward-only SQL migration runner.

Each migrations/NNNN_name.sql file is applied once, inside one transaction, and recorded in
schema_migrations with a checksum. Editing an already-applied file is an error (write a new
migration instead). A Postgres advisory lock serialises concurrent runners (e.g. api replicas).
"""

import hashlib
import sys
from pathlib import Path

import psycopg

from app.config import get_settings

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
_ADVISORY_LOCK_ID = 7_281_001


class MigrationError(RuntimeError):
    pass


def apply_migrations(conninfo: str, migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply pending migrations; return the versions applied by this call."""
    applied_now: list[str] = []
    with psycopg.connect(conninfo, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (_ADVISORY_LOCK_ID,))
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version    text PRIMARY KEY,
                    checksum   text NOT NULL,
                    applied_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
            done = dict(conn.execute("SELECT version, checksum FROM schema_migrations").fetchall())
            for path in sorted(migrations_dir.glob("*.sql")):
                version = path.stem
                sql = path.read_text()
                checksum = hashlib.sha256(sql.encode()).hexdigest()
                if version in done:
                    if done[version] != checksum:
                        raise MigrationError(
                            f"{version} was modified after being applied; add a new migration instead"
                        )
                    continue
                with conn.transaction():
                    conn.execute(sql)  # no params -> multi-statement script is allowed
                    conn.execute(
                        "INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)",
                        (version, checksum),
                    )
                applied_now.append(version)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_ADVISORY_LOCK_ID,))
    return applied_now


def main() -> int:
    applied = apply_migrations(get_settings().database_url)
    print(f"applied {len(applied)} migration(s): {', '.join(applied) or 'nothing to do'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
