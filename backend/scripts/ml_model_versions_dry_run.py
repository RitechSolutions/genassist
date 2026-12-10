#!/usr/bin/env python3
"""Report what the ML model versions migration (00137) will do, without writing anything.

For the master database and each active tenant database, it counts the live models,
the ones that already have a version, the ones that will get an Active v1, and the
ones that will get none because their file is gone, and lists the last group. It
uses the migration's own SQL, so the counts match what the upgrade writes.

Run it before deploying, and again after the upgrade: by then every live model with
a file reports "already versioned".

    python scripts/ml_model_versions_dry_run.py [--url postgresql://...]
"""

import argparse
import importlib.util
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sqlalchemy as sa  # noqa: E402

_MIGRATION = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "00137_add_ml_model_versions.py"


def _load_migration():
    spec = importlib.util.spec_from_file_location("migration_00137", _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _status_sql(migration, versions_table_exists: bool) -> str:
    if versions_table_exists:
        return migration.STATUS_SQL
    # Before the upgrade the versions table doesn't exist, so no model has a version.
    return migration.STATUS_SQL.replace(migration.HAS_VERSION, "false")


def report(conn, migration) -> dict:
    """Counts for one database, read-only."""
    exists = conn.execute(sa.text("SELECT to_regclass('ml_model_versions') IS NOT NULL")).scalar_one()
    rows = conn.execute(sa.text(_status_sql(migration, exists))).all()
    versioned = [r for r in rows if r.has_version]
    missing = [r for r in rows if not r.has_version and not r.file_present]
    return {
        "live": len(rows),
        "already_versioned": len(versioned),
        "will_get_v1": len(rows) - len(versioned) - len(missing),
        "no_version_file_missing": [(str(r.id), r.name) for r in missing],
    }


def _print(label: str, counts: dict) -> None:
    missing = counts["no_version_file_missing"]
    print(f"{label}: {counts['live']} live models, {counts['already_versioned']} already versioned, "
          f"{counts['will_get_v1']} will get v1, {len(missing)} get no version (file missing)")
    for model_id, name in missing:
        print(f"    file missing: {model_id}  {name}")


def _databases(url: str | None) -> list[tuple[str, str]]:
    if url:
        return [("database", url)]
    from app.core.config.settings import settings

    databases = [("master", settings.DATABASE_URL_SYNC)]
    if settings.MULTI_TENANT_ENABLED:
        engine = sa.create_engine(settings.get_tenant_database_url_sync())
        try:
            with engine.connect() as conn:
                slugs = conn.execute(sa.text("SELECT slug FROM tenants WHERE is_active IS TRUE")).scalars().all()
        finally:
            engine.dispose()
        databases += [(f"tenant {slug}", settings.get_tenant_database_url_sync(slug)) for slug in slugs]
    return databases


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", help="One database to check, instead of master and every active tenant")
    args = parser.parse_args()

    migration = _load_migration()
    failed = False
    for label, url in _databases(args.url):
        engine = sa.create_engine(url)
        try:
            with engine.connect() as conn:
                conn.execute(sa.text("SET TRANSACTION READ ONLY"))
                _print(label, report(conn, migration))
                conn.rollback()
        except Exception as e:  # one unreachable tenant shouldn't hide the others
            failed = True
            print(f"{label}: failed: {e}", file=sys.stderr)
        finally:
            engine.dispose()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
