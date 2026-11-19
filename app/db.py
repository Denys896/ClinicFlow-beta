import json

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from .config import SQLALCHEMY_URL

engine = create_engine(SQLALCHEMY_URL, pool_pre_ping=True, json_serializer=lambda o: json.dumps(o, default=str))
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def get_session():
    """One session (= one transaction) per request: commit when the handler succeeds, roll back on any error."""
    with SessionLocal() as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
