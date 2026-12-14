"""Database configuration and session management."""
import os
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, declarative_base

DATABASE_DIR = os.environ.get("BUDGET_DATA_DIR", os.path.join(os.path.dirname(__file__), "data"))
os.makedirs(DATABASE_DIR, exist_ok=True)
DATABASE_PATH = os.path.join(DATABASE_DIR, "budget.db")
DATABASE_URL = f"sqlite:///{DATABASE_PATH}"

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})

# Enable WAL mode and foreign keys for SQLite
@event.listens_for(engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    """Dependency that provides a database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    """Create all tables, plus lightweight column migrations for existing DBs."""
    from . import models  # noqa: F401
    Base.metadata.create_all(bind=engine)
    _migrate(engine)


def _migrate(engine):
    """Add columns that create_all cannot add to pre-existing tables (SQLite)."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    tables = inspector.get_table_names()
    if "transactions" in tables:
        columns = {c["name"] for c in inspector.get_columns("transactions")}
        if "recurring_payment_id" not in columns:
            with engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE transactions ADD COLUMN recurring_payment_id INTEGER "
                    "REFERENCES recurring_payments(id) ON DELETE SET NULL"
                ))
        # Report-exclusion + internal-transfer columns (Dec 2026)
        additions = {
            "excluded_from_reports": "BOOLEAN NOT NULL DEFAULT 0",
            "internal_transfer": "BOOLEAN NOT NULL DEFAULT 0",
            "transfer_counterpart_id":
                "INTEGER REFERENCES transactions(id) ON DELETE SET NULL",
            "transfer_source": "VARCHAR(20)",
            "transfer_override": "VARCHAR(20)",
        }
        for column, ddl in additions.items():
            if column not in columns:
                with engine.begin() as conn:
                    conn.execute(text(
                        f"ALTER TABLE transactions ADD COLUMN {column} {ddl}"
                    ))
    if "recurring_payments" in tables:
        # Learned-alias / merchant-classification columns (Dec 2026)
        columns = {c["name"] for c in inspector.get_columns("recurring_payments")}
        additions = {
            "aliases": "TEXT NOT NULL DEFAULT '[]'",
            "merchant_name": "VARCHAR(255)",
            "suggested_category": "VARCHAR(100)",
        }
        for column, ddl in additions.items():
            if column not in columns:
                with engine.begin() as conn:
                    conn.execute(text(
                        f"ALTER TABLE recurring_payments ADD COLUMN {column} {ddl}"
                    ))
