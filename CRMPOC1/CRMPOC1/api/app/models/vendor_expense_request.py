"""An extra expense a vendor raises themselves against one of their own orders.

It goes through four approvers in turn: Sub Admin, Accounts, Audit, Admin. Each approves, or rejects with a reason
(a rejection closes the request; the vendor raises a corrected one). Only the Admin's approval posts to the vendor's
ledger, as an amount INDcool owes the vendor (Dena hai / Cr). Nothing is posted before that.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.database import Base
from app.models._mixins import TimestampMixin

STAGE_ROLES = ("sub_admin", "accounts", "audit", "admin")
STAGE_LABELS = ("Sub Admin", "Accounts", "Audit", "Admin")
KINDS = ("Freight / transport", "Installation", "Repair / spares", "Other")


class VendorExpenseRequest(Base, TimestampMixin):
    __tablename__ = "vendor_expense_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), nullable=False, index=True)
    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    amount: Mapped[float] = mapped_column(Numeric(12, 2), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    proof_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    raised_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    # 0..3 = waiting for that approver (see STAGE_ROLES); 4 = all approved
    stage: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="Pending", index=True)  # Pending | Posted | Rejected
    ledger_entry_id: Mapped[int | None] = mapped_column(ForeignKey("account_ledger_entries.id"), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class VendorExpenseStep(Base):
    """Every raise, approval and rejection, kept as it happened."""

    __tablename__ = "vendor_expense_steps"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("vendor_expense_requests.id"), nullable=False, index=True)
    stage: Mapped[int | None] = mapped_column(Integer, nullable=True)
    action: Mapped[str] = mapped_column(String(30), nullable=False)  # raised | approved | rejected | posted
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
