#!/usr/bin/env python3
"""Verify or recover an interrupted PR77 DDL from its private durable journal."""
import argparse
import importlib.util
import json
import os
from pathlib import Path

from sqlalchemy import create_engine

MIGRATION = Path(__file__).resolve().parents[2] / "backend/alembic/versions/20261211_0016_draw_intervals.py"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify-upgraded", action="store_true", help="verify the completed upgrade")
    mode.add_argument("--restore", action="store_true", help="restore schema only, after stopping all writers")
    parser.add_argument("--writers-stopped", action="store_true")
    args = parser.parse_args()
    if args.restore and not args.writers_stopped:
        parser.error("--restore requires --writers-stopped")
    if args.journal.is_symlink() or not args.journal.is_file() or args.journal.stat().st_mode & 0o077:
        parser.error("journal must be a private regular file")
    spec = importlib.util.spec_from_file_location("pr77_ddl", MIGRATION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(os.environ["DATABASE_URL"], hide_parameters=True)
    with engine.begin() as bind:
        if bind.dialect.name != "mysql":
            raise RuntimeError("PR77 DDL recovery requires MySQL")
        journal = json.loads(args.journal.read_text(encoding="utf-8"))
        if args.verify_upgraded:
            migration.verify_upgrade(bind, journal)
        else:
            migration.recover(bind, journal, verify_only=not args.restore)
    state = "upgraded" if args.verify_upgraded else "pre-migration"
    print(f"PR77 {state} trigger and column contract verified")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Keep driver diagnostics and database credentials out of operator logs.
        raise SystemExit(f"PR77 DDL recovery stopped ({type(exc).__name__}); keep writers stopped") from None
