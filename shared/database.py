"""
Database engine + session setup.

DATABASE_URL example (Azure Database for PostgreSQL Flexible Server):
  postgresql+psycopg://<user>:<password>@<host>:5432/<dbname>?sslmode=require
"""

import os

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool, StaticPool

from db.base import Base as Base

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite+pysqlite:///./jobprocess.db")


def create_database_engine(url: str):
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite":
        if parsed.database in (None, "", ":memory:") or parsed.query.get("mode") == "memory":
            return create_engine(
                url, pool_pre_ping=True, connect_args={"check_same_thread": False},
                poolclass=QueuePool, pool_size=1, max_overflow=0,
            )
        return create_engine(url, pool_pre_ping=True, connect_args={"check_same_thread": False})
    return create_engine(url, pool_pre_ping=True)


engine = create_database_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# The eager test queue runs nested sessions synchronously on the same connection.
testing_engine = create_engine(
    "sqlite+pysqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=testing_engine)


def get_db():
    """FastAPI dependency: yields a DB session, closes it after the request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_testing_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
