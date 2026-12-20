import os
from pathlib import Path
from sqlite3 import Connection

from sqlalchemy import URL, Engine, create_engine, event

ROOT = Path(__file__).resolve().parents[1]


def data_directory() -> Path:
    return Path(os.getenv("JAILBREAK_DATA_DIR") or ROOT / "data").resolve()


def database_url(directory: Path) -> URL:
    return URL.create("sqlite", database=str(directory / "arena.sqlite3"))


def _enable_foreign_keys(connection: Connection, _record) -> None:
    connection.execute("PRAGMA foreign_keys = ON")


def open_engine(directory: Path) -> Engine:
    directory.mkdir(parents=True, exist_ok=True)
    engine = create_engine(database_url(directory))
    event.listen(engine, "connect", _enable_foreign_keys)
    return engine
