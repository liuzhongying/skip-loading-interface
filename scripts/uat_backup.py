"""Validate and snapshot an existing Skip Loading SQLite database."""

import os
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterator
from uuid import uuid4


def _check_path(path: Path) -> None:
    for part in (path, *path.parents):
        if part.is_symlink() or (hasattr(part, "is_junction") and part.is_junction()):
            raise ValueError(f"Linked paths are not allowed: {part}")


def _check_tables(conn: sqlite3.Connection) -> None:
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    )}
    missing = {"requests", "mc_entries"} - tables
    if missing:
        raise ValueError("Missing SQLite tables: " + ", ".join(sorted(missing)))


@contextmanager
def _source(path: Path) -> Iterator[sqlite3.Connection]:
    _check_path(path)
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"Expected an existing non-empty database file: {path}")
    uri = path.absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=2)) as conn:
        _check_tables(conn)
        yield conn


def validate_db(path: Path) -> None:
    """Check the database identity without requiring any business records."""
    with _source(path):
        pass


def backup_db(path: Path, directory: Path) -> Path:
    """Publish a checked, standalone snapshot on a local hard-link capable disk."""
    _check_path(directory)
    with _source(path) as source:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with TemporaryDirectory(dir=directory, prefix=".uat-") as staging:
            snapshot = Path(staging) / "snapshot.db"
            snapshot.touch(mode=0o600, exist_ok=False)
            with closing(sqlite3.connect(snapshot, timeout=2)) as target:
                # sqlite3.backup retries BUSY/LOCKED independently of connect timeout.
                deadline = time.monotonic() + 30

                def progress(status: int, remaining: int, total: int) -> None:
                    if status != sqlite3.SQLITE_DONE and time.monotonic() >= deadline:
                        raise TimeoutError("SQLite backup exceeded 30 seconds")

                source.backup(target, pages=256, progress=progress, sleep=0.1)
                if target.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                    raise sqlite3.DatabaseError("Cannot make a standalone snapshot")
                _check_tables(target)
                if target.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise sqlite3.DatabaseError("Snapshot failed integrity_check")

            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            final = directory / f"uat-{stamp}-{uuid4().hex}.db"
            # Atomic publication fails if the destination already exists.
            os.link(snapshot, final)
            return final
