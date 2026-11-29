from alembic import context
from sqlalchemy import text

from app.database import create_database_engine
from app.models import Base
from settings import load_settings


def run_migrations_offline() -> None:
    context.configure(
        dialect_name="postgresql", target_metadata=Base.metadata, literal_binds=True
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    settings = load_settings()
    engine = create_database_engine(settings)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=Base.metadata)
            with context.begin_transaction():
                context.run_migrations()
            if settings.pg_user == "lifeflow_migrator":
                with connection.begin():
                    connection.execute(
                        text(
                            "REVOKE ALL ON TABLE alembic_version FROM lifeflow_runtime"
                        )
                    )
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
