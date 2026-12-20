"""Use the same paths and SQLite settings for CLI and app migrations."""

from sqlalchemy import Connection
from alembic import context

from storage.database import data_directory, database_url, open_engine
from storage.models import Base


def migrate(connection: Connection) -> None:
    context.configure(
        connection=connection, target_metadata=Base.metadata, render_as_batch=True
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(
        url=database_url(data_directory()),
        target_metadata=Base.metadata,
        literal_binds=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()
elif "connection" in context.config.attributes:
    migrate(context.config.attributes["connection"])
else:
    engine = open_engine(data_directory())
    try:
        with engine.connect() as connection:
            migrate(connection)
    finally:
        engine.dispose()
