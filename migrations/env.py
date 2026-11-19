from alembic import context
from sqlalchemy import create_engine

from app.config import SQLALCHEMY_URL
from app.models import Base

with create_engine(SQLALCHEMY_URL).connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
