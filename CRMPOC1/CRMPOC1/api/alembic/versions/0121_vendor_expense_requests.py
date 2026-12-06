"""vendor expense requests: raised by the vendor, approved by Sub Admin, Accounts, Audit and Admin, then posted to the ledger

Revision ID: 0121_vendor_expense_requests
Revises: 0120_ledger_opening_dates
"""
import sqlalchemy as sa
from alembic import op

revision = "0121_vendor_expense_requests"
down_revision = "0120_ledger_opening_dates"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    tables = insp.get_table_names()
    if "vendor_expense_requests" not in tables:
        op.create_table(
            "vendor_expense_requests",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id"), nullable=False, index=True),
            sa.Column("vendor_id", sa.Integer(), sa.ForeignKey("vendors.id"), nullable=False, index=True),
            sa.Column("kind", sa.String(40), nullable=False),
            sa.Column("amount", sa.Numeric(12, 2), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("proof_path", sa.String(500), nullable=True),
            sa.Column("raised_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("stage", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(20), nullable=False, server_default="Pending", index=True),
            sa.Column("ledger_entry_id", sa.Integer(), sa.ForeignKey("account_ledger_entries.id"), nullable=True),
            sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
    if "vendor_expense_steps" not in tables:
        op.create_table(
            "vendor_expense_steps",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("request_id", sa.Integer(), sa.ForeignKey("vendor_expense_requests.id"), nullable=False, index=True),
            sa.Column("stage", sa.Integer(), nullable=True),
            sa.Column("action", sa.String(30), nullable=False),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("vendor_expense_steps")
    op.drop_table("vendor_expense_requests")
