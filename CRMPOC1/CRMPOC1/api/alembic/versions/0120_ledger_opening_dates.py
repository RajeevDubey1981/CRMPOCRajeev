"""ledger: whether an opening balance's date was confirmed, and a log of every change to it

Revision ID: 0120_ledger_opening_dates
Revises: 0119_service_reject_window
"""
import sqlalchemy as sa
from alembic import op

revision = "0120_ledger_opening_dates"
down_revision = "0119_service_reject_window"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if "date_confirmed_at" not in {c["name"] for c in insp.get_columns("account_ledger_entries")}:
        op.add_column("account_ledger_entries", sa.Column("date_confirmed_at", sa.DateTime(timezone=True), nullable=True))
    if "ledger_opening_date_changes" not in insp.get_table_names():
        op.create_table(
            "ledger_opening_date_changes",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("entry_id", sa.Integer(), sa.ForeignKey("account_ledger_entries.id"), nullable=False, index=True),
            sa.Column("old_date", sa.Date(), nullable=True),
            sa.Column("new_date", sa.Date(), nullable=False),
            sa.Column("changed_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("changed_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("ledger_opening_date_changes")
    op.drop_column("account_ledger_entries", "date_confirmed_at")
