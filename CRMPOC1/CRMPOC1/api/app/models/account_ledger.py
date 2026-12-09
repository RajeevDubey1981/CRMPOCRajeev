"""A plain Dr/Cr ledger shared by vendors and engineers. "Credit" is an amount INDcool owes the party
(an OEM bill, a service/installation payout); "Debit" is an amount already paid to them (a bank
statement line, a manual entry, a return). Balance = sum(credit) - sum(debit): positive means INDcool
still owes the party.
"""

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.database import Base

PARTY_TYPES = ("vendor", "engineer", "courier")
ENTRY_TYPES = ("credit", "debit")
# Where an entry came from: "opening" (set once per party), "oem_bill" (auto, from an order's bill
# amount), "freight" (auto, from an order's freight amount, courier party only), "bank_statement"
# (Accounts' upload/match), "manual" (a one-off entry), "return" (Accounts processing a returned/
# cancelled order), "job_payout" (auto, from an existing service/installation payment approval),
# "vendor_approved_expense" (an extra-expense approval the vendor themselves accepted).
SOURCE_TYPES = ("opening", "oem_bill", "freight", "return_freight", "bank_statement", "manual", "return", "job_payout", "vendor_approved_expense", "vendor_expense_request")


class AccountLedgerEntry(Base):
    __tablename__ = "account_ledger_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    party_type: Mapped[str] = mapped_column(String(10), nullable=False, index=True)  # vendor | engineer
    party_id: Mapped[int] = mapped_column(nullable=False, index=True)  # Vendor.id or User.id, by party_type
    entry_type: Mapped[str] = mapped_column(String(10), nullable=False)  # credit | debit
    amount: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    source_type: Mapped[str] = mapped_column(String(30), nullable=False)
    # Free-form reference, not a real FK (it points at different tables depending on source_type):
    # an Order id for oem_bill/return, a ServicePaymentRequest/installation payment id for job_payout, etc.
    source_id: Mapped[Optional[int]] = mapped_column(nullable=True)
    entry_date: Mapped[date] = mapped_column(Date, nullable=False)
    created_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # Set on the handful of debit entries that go through Audit (manual entries, returns, bank statement
    # confirmations): which PendingLedgerPayment Audit approved to produce this row.
    # Unique (not just indexed): a second entry for the same approved pending payment would mean it got
    # posted twice -- the row-level locks in account_ledger.py are the primary defense against that race,
    # this constraint is the backstop that makes it impossible even if a lock is ever missed.
    pending_payment_id: Mapped[Optional[int]] = mapped_column(ForeignKey("pending_ledger_payments.id"), nullable=True, unique=True)
    # True only when an Admin posted one of those same debit kinds directly, skipping Audit. Never set
    # for credits or for flows Audit was never part of (OEM bill, job payout, vendor-approved expense).
    audit_bypassed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    # Opening balances only: set once someone has chosen the real date. Older ones carry just the day they were typed in.
    date_confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Set when Accounts, Audit, a Sub Admin or the Admin looked at a possible double entry and said it is correct.
    duplicate_checked_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    duplicate_checked_by_user_id: Mapped[Optional[int]] = mapped_column(nullable=True)


class LedgerEntryDeletion(Base):
    """What an Admin deleted from a ledger, who did it and why. The entry itself is gone for good."""

    __tablename__ = "ledger_entry_deletions"

    id: Mapped[int] = mapped_column(primary_key=True)
    party_type: Mapped[str] = mapped_column(String(10), nullable=False)
    party_id: Mapped[int] = mapped_column(nullable=False, index=True)
    entry_type: Mapped[str] = mapped_column(String(10), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    source_type: Mapped[str] = mapped_column(String(30), nullable=False)
    entry_date: Mapped[date] = mapped_column(Date, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    deleted_by_user_id: Mapped[Optional[int]] = mapped_column(nullable=True)
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class LedgerOpeningDateChange(Base):
    """Who moved an opening balance to which date, and from which."""

    __tablename__ = "ledger_opening_date_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("account_ledger_entries.id"), nullable=False, index=True)
    old_date: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    new_date: Mapped[date] = mapped_column(Date, nullable=False)
    changed_by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
