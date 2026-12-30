"""Run the whole pipeline: load, repair, reconcile, then write the documents.

    python -m pipeline.run            uses swiftship.db in the project folder
    python -m pipeline.run other.db   uses another database file
"""

import sqlite3
import sys
from pathlib import Path

import config
from pipeline import db, ingest, reconcile
from pipeline.normalize import money
from pipeline.summary import summarize


def refresh(conn: sqlite3.Connection) -> None:
    """Recalculate everything that depends on the loaded records."""
    with db.transaction(conn):
        ingest.repair_carriers(conn)
        reconcile.rebuild_exceptions(conn)


def build(conn: sqlite3.Connection, folder: Path = config.SEED_DIR) -> list[ingest.LoadResult]:
    results = ingest.load_folder(conn, folder)
    refresh(conn)
    return results


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else config.DEFAULT_DB
    conn = db.connect(path)
    try:
        results = build(conn)
    except FileNotFoundError as error:
        sys.exit(str(error))
    for r in results:
        print(f"{r.source_file:24} read {r.read:4}  loaded {r.loaded:4}  skipped {r.skipped:4}  set aside {r.quarantined:3}")
    summary = summarize(conn)
    print(f"\nTotal at risk: {money(summary['total_cents'])} in {summary['exception_count']} exceptions")
    for name, part in summary["by_type"].items():
        print(f"  {name:20} {money(part['amount_cents']):>12}  ({part['count']})")
    conn.close()


if __name__ == "__main__":
    main()
