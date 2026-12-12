"""Open SQLite connections and apply the packaged baseline schema."""

from collections.abc import Iterator
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path
import sqlite3


SCHEMA_VERSION = 1


def connect_database(path: str | Path) -> sqlite3.Connection:
    """Open a caller-owned connection with explicit transactions and foreign keys."""
    connection = sqlite3.connect(path, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise sqlite3.OperationalError("SQLite could not enable foreign key enforcement")
        connection.row_factory = sqlite3.Row
        return connection
    except BaseException:
        connection.close()
        raise


@contextmanager
def transaction(connection: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Reserve a writer before reading state that will be used to make writes."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def initialize_database(connection: sqlite3.Connection) -> None:
    """Create or reapply the baseline without replacing existing data."""
    if connection.in_transaction:
        raise sqlite3.ProgrammingError("Initialize the database outside a transaction")
    if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        raise sqlite3.ProgrammingError("Open the database with foreign keys enabled")

    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, SCHEMA_VERSION):
        raise sqlite3.OperationalError(f"Unsupported database schema version: {version}")

    schema = files(__package__).joinpath("schema.sql").read_text(encoding="utf-8")
    # executescript commits an open transaction first. The transaction guard above
    # prevents an implicit commit of caller writes. The script owns its transaction.
    try:
        connection.executescript(
            f"BEGIN IMMEDIATE;\n{schema}\nPRAGMA user_version = {SCHEMA_VERSION};\nCOMMIT;"
        )
    except BaseException:
        connection.rollback()
        raise
