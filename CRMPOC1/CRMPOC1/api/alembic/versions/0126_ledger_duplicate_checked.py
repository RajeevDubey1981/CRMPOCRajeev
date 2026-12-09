"""ledger entries: a person can mark a possible double entry as checked and correct

Revision ID: 0126_ledger_duplicate_checked
Revises: 0125_audit_payment_history
"""
import sqlalchemy as sa
from alembic import op

revision = "0126_ledger_duplicate_checked"
down_revision = "0125_audit_payment_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("account_ledger_entries")}
    if "duplicate_checked_at" not in cols:
        op.add_column("account_ledger_entries", sa.Column("duplicate_checked_at", sa.DateTime(timezone=True), nullable=True))
    if "duplicate_checked_by_user_id" not in cols:
        op.add_column("account_ledger_entries", sa.Column("duplicate_checked_by_user_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("account_ledger_entries", "duplicate_checked_by_user_id")
    op.drop_column("account_ledger_entries", "duplicate_checked_at")
