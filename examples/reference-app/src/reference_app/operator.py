"""Offline reference operator. The same backup adapter supports live snapshots."""

import argparse
import sqlite3
from pathlib import Path

from joinery.backup import Archive
from joinery.db.engine import create_db_engine
from joinery.db.migrations import verify_database_file
from joinery.lock import InstanceLock


def clean(c: sqlite3.Connection) -> None:
    c.execute("DELETE FROM user_sessions")
    c.execute("DELETE FROM agent_credentials")
    c.execute("DELETE FROM idempotency_records")
    c.execute("DELETE FROM joinery_jobs")
    c.execute("DELETE FROM search_index")
    c.execute("INSERT INTO search_index SELECT 'collection',id,id,title,'' FROM collections")
    c.execute("INSERT INTO search_index SELECT 'item',id,collection_id,name,note FROM items")


archive = Archive("reference", "0007_media", clean)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["doctor", "backup", "restore"])
    parser.add_argument("root", type=Path)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    if args.operation != "doctor" and not args.archive:
        parser.error("--archive is required")
    if args.operation == "restore":
        archive.restore(args.archive, args.root)
    else:
        db = args.root / "db" / "reference.sqlite3"
        with InstanceLock(args.root, holder="operator"):
            if verify_database_file(db) != (archive.revision,):
                raise ValueError("Wrong schema")
            if args.operation == "backup":
                engine = create_db_engine(db)
                try:
                    archive.backup(engine, args.root, args.archive)
                finally:
                    engine.dispose()
    print('{"ok":true}')


if __name__ == "__main__":
    main()
