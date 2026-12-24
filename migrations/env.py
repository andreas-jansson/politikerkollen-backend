from alembic import context

from app.db import get_engine
from app.models import Base


def run() -> None:
    connection = context.config.attributes.get("connection")
    if connection is not None:
        configure(connection)
        return
    with get_engine().connect() as connection:
        configure(connection)
        connection.commit()


def configure(connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


run()
