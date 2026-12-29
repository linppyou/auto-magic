"""Database settings shared by the API, migrations and administrative commands."""

import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from fastapi import Request
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


@dataclass(frozen=True)
class Settings:
    database_url: str
    data_dir: Path
    trusted_root: Path
    max_package_bytes: int = 1024 * 1024 * 1024

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = Path(os.environ.get("AM_DATA_DIR", "deploy/data")).resolve()
        return cls(
            database_url=os.environ.get("AM_DATABASE_URL", f"sqlite:///{data_dir / 'server.db'}"),
            data_dir=data_dir,
            trusted_root=Path(os.environ.get("AM_TRUSTED_ROOT", str(data_dir / "root.json"))),
            max_package_bytes=int(os.environ.get("AM_MAX_PACKAGE_BYTES", "1073741824")),
        )


def utc_now() -> datetime:
    return datetime.now(UTC)


def build_engine(settings: Settings) -> Engine:
    settings.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    kwargs = {}
    if settings.database_url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 15}
        if settings.database_url.endswith(":memory:"):
            kwargs["poolclass"] = StaticPool
    engine = create_engine(settings.database_url, **kwargs, pool_pre_ping=True)
    if engine.dialect.name == "sqlite":

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

    return engine


def get_db(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine, expire_on_commit=False) as db:
        yield db


def migration_config(connection):
    from alembic.config import Config

    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    config.attributes["connection"] = connection
    return config


def migrate(engine: Engine) -> None:
    from alembic import command

    with engine.begin() as connection:
        command.upgrade(migration_config(connection), "head")


def request_time(request: Request) -> datetime:
    return request.app.state.clock()


def utc(value: datetime | None) -> datetime | None:
    # SQLite drops the timezone of DateTime values. All writers here use UTC.
    if value is None:
        return None
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
