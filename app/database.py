from __future__ import annotations

import os
from collections.abc import Generator

from starlette.requests import HTTPConnection
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://puzzary:puzzary@db:5432/puzzary")

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    pass


def get_db(connection: HTTPConnection) -> Generator[Session, None, None]:
    db = SessionLocal()
    connection.state.db_session = db
    try:
        yield db
    finally:
        connection.state.db_session = None
        db.close()
