from alembic import context
from app.config import Settings
from app.db.models import SQLModel
from app.db.session import MIGRATION_LOCK_ID, database, lock


def run(connection):
    context.configure(
        connection=connection,
        target_metadata=SQLModel.metadata,
        render_as_batch=connection.dialect.name == "sqlite",
    )
    with context.begin_transaction():
        context.run_migrations()


existing = context.config.attributes.get("connection")
if existing is not None:
    run(existing)
else:
    settings = Settings()
    engine = database(settings)
    with lock(engine, settings, MIGRATION_LOCK_ID), engine.begin() as connection:
        run(connection)
