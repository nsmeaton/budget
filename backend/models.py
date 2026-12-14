"""SQLAlchemy ORM models for Budget app."""
from datetime import datetime, date
from sqlalchemy import (
    Column, Integer, String, Text, Float, Boolean, Date, DateTime,
    ForeignKey, LargeBinary, Index
)
from sqlalchemy.orm import relationship
from .database import Base


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(80), unique=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class Account(Base):
    __tablename__ = "accounts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    bank_name = Column(String(100), nullable=False)
    account_name = Column(String(100), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    bank_profile = relationship("BankProfile", back_populates="account", uselist=False, cascade="all, delete-orphan")
    transactions = relationship("Transaction", back_populates="account", cascade="all, delete-orphan")
    uploaded_files = relationship("UploadedFile", back_populates="account", cascade="all, delete-orphan")


class BankProfile(Base):
    __tablename__ = "bank_profiles"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, unique=True)
    date_column = Column(Integer, nullable=False)
    description_column = Column(Integer, nullable=False)
    amount_column = Column(Integer, nullable=True)
    debit_column = Column(Integer, nullable=True)
    credit_column = Column(Integer, nullable=True)
    balance_column = Column(Integer, nullable=True)
    date_format = Column(String(30), nullable=False, default="DD/MM/YYYY")
    has_header = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    account = relationship("Account", back_populates="bank_profile")


class CategoryGroup(Base):
    __tablename__ = "category_groups"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(100), nullable=False, unique=True)

    categories = relationship("Category", back_populates="group", cascade="all, delete-orphan")


class Category(Base):
    __tablename__ = "categories"

    id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(Integer, ForeignKey("category_groups.id", ondelete="CASCADE"), nullable=False)
    name = Column(String(100), nullable=False)
    default_tier = Column(String(20), nullable=True)  # Essential, Optional, Discretionary, Savings, Transfer
    created_at = Column(DateTime, default=datetime.utcnow)

    group = relationship("CategoryGroup", back_populates="categories")
    transactions = relationship("Transaction", back_populates="category")
    rules = relationship("Rule", back_populates="category")


class Rule(Base):
    __tablename__ = "rules"

    id = Column(Integer, primary_key=True, autoincrement=True)
    match_pattern = Column(String(255), nullable=False)
    match_type = Column(String(20), nullable=False, default="contains")  # contains, starts_with, exact
    category_id = Column(Integer, ForeignKey("categories.id", ondelete="CASCADE"), nullable=False)
    default_tier = Column(String(20), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    category = relationship("Category", back_populates="rules")


class Transaction(Base):
    __tablename__ = "transactions"
    __table_args__ = (
        Index("idx_transactions_date", "date"),
        Index("idx_transactions_account", "account_id"),
        Index("idx_transactions_category", "category_id"),
        Index("idx_transactions_flow_type", "flow_type"),
        Index("idx_transactions_tier", "tier"),
        Index("idx_transactions_parent", "parent_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    parent_id = Column(Integer, ForeignKey("transactions.id", ondelete="CASCADE"), nullable=True)
    date = Column(Date, nullable=False)
    description = Column(Text, nullable=False)
    amount = Column(Float, nullable=False)  # positive = in, negative = out
    balance = Column(Float, nullable=True)
    direction = Column(String(5), nullable=False)  # 'in' or 'out'
    flow_type = Column(String(20), nullable=True)  # income, spending, transfer
    income_type = Column(String(20), nullable=True)  # salary, bonus, rsu, investments
    tier = Column(String(20), nullable=True)  # Essential, Optional, Discretionary, Savings, Transfer
    category_id = Column(Integer, ForeignKey("categories.id", ondelete="SET NULL"), nullable=True)
    item = Column(Text, nullable=True)
    is_split = Column(Boolean, default=False)
    rule_id = Column(Integer, ForeignKey("rules.id", ondelete="SET NULL"), nullable=True)
    recurring_payment_id = Column(
        Integer, ForeignKey("recurring_payments.id", ondelete="SET NULL"), nullable=True
    )
    # Excluded from all reports/totals (stays in DB, visible in Transactions).
    # For rare very large purchases that would skew monthly results.
    excluded_from_reports = Column(Boolean, nullable=False, default=False)
    # Money moved between Nick's own accounts — counts as null everywhere.
    internal_transfer = Column(Boolean, nullable=False, default=False)
    # The other leg of a matched internal-transfer pair, when known.
    transfer_counterpart_id = Column(
        Integer, ForeignKey("transactions.id", ondelete="SET NULL"), nullable=True
    )
    # auto_pair | auto_one_sided | manual | None — how internal_transfer was set
    transfer_source = Column(String(20), nullable=True)
    # Nick's persisted decision: 'internal' | 'not_internal' | None.
    # Always wins over auto-detection (feedback learning, as with recurring).
    transfer_override = Column(String(20), nullable=True)
    source_file_id = Column(Integer, ForeignKey("uploaded_files.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    account = relationship("Account", back_populates="transactions")
    category = relationship("Category", back_populates="transactions")
    rule = relationship("Rule")
    recurring_payment = relationship("RecurringPayment", back_populates="transactions")
    source_file = relationship("UploadedFile", back_populates="transactions")
    parent = relationship(
        "Transaction", remote_side=[id], backref="children",
        foreign_keys=[parent_id],
    )
    transfer_counterpart = relationship(
        "Transaction", remote_side=[id], foreign_keys=[transfer_counterpart_id]
    )


class RecurringPayment(Base):
    """A detected recurring payment (direct debit, subscription, standing order...).

    Detection only ever creates rows with status="suggested"; Nick confirms or
    dismisses each one. Re-running detection updates the stats in place and
    never resets a status/name/category Nick has set.
    """

    __tablename__ = "recurring_payments"
    __table_args__ = (
        Index("idx_recurring_key", "payee_key", "account_id", "direction", unique=True),
        Index("idx_recurring_status", "status"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    payee_key = Column(String(255), nullable=False)  # normalised payee
    display_name = Column(String(255), nullable=False)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    direction = Column(String(5), nullable=False, default="out")  # 'in' or 'out'
    # weekly | fortnightly | four_weekly | monthly | quarterly | annual
    cadence = Column(String(20), nullable=False)
    # direct_debit | standing_order | card | other (from description markers)
    payment_type = Column(String(20), nullable=False, default="other")
    # fixed | near_fixed | variable
    amount_behaviour = Column(String(20), nullable=False, default="fixed")
    typical_day = Column(Integer, nullable=True)  # nominal day of month (monthly+)
    typical_weekday = Column(Integer, nullable=True)  # 0=Mon (weekly/fortnightly/4-weekly)
    occurrence_count = Column(Integer, nullable=False, default=0)
    amount_median = Column(Float, nullable=False, default=0.0)  # absolute value
    amount_min = Column(Float, nullable=False, default=0.0)
    amount_max = Column(Float, nullable=False, default=0.0)
    amount_latest = Column(Float, nullable=False, default=0.0)
    annualised_cost = Column(Float, nullable=False, default=0.0)
    confidence = Column(Float, nullable=False, default=0.0)  # 0..1
    provisional = Column(Boolean, default=False)  # only 2 occurrences seen
    price_rise = Column(Boolean, default=False)  # latest stepped up vs earlier median
    first_seen = Column(Date, nullable=True)
    last_seen = Column(Date, nullable=True)
    next_expected = Column(Date, nullable=True)
    category_id = Column(Integer, ForeignKey("categories.id", ondelete="SET NULL"), nullable=True)
    tier = Column(String(20), nullable=True)
    # suggested | confirmed | dismissed | ended
    status = Column(String(20), nullable=False, default="suggested")
    # True once Nick edits name/category, so detection stops overwriting them
    user_edited = Column(Boolean, default=False)
    # Learned mappings (feedback learning): JSON list of variant payee keys
    # seen for this payment, so a dismissed/confirmed payee reappearing
    # under a variant description matches this row instead of resurfacing
    # as a fresh suggestion.
    aliases = Column(Text, nullable=False, default="[]")
    # Merchant knowledge-base classification, when recognised
    merchant_name = Column(String(255), nullable=True)
    suggested_category = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    account = relationship("Account")
    category = relationship("Category")
    transactions = relationship("Transaction", back_populates="recurring_payment")


class UploadedFile(Base):
    __tablename__ = "uploaded_files"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_id = Column(Integer, ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False)
    filename = Column(String(255), nullable=False)
    encrypted_data = Column(LargeBinary, nullable=False)
    import_date = Column(DateTime, default=datetime.utcnow)
    transaction_count = Column(Integer, default=0)

    account = relationship("Account", back_populates="uploaded_files")
    transactions = relationship("Transaction", back_populates="source_file")
