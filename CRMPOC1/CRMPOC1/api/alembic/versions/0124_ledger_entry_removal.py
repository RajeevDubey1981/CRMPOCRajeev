"""ledger entries: Admin can delete one for good, with a reason; a small record of each deletion is kept

Revision ID: 0124_ledger_entry_removal
Revises: 0123_expense_review_and_reraise
"""
import sqlalchemy as sa
from alembic import op

revision = "0124_ledger_entry_removal"
down_revision = "0123_expense_review_and_reraise"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if "ledger_entry_deletions" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        "ledger_entry_deletions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("party_type", sa.String(10), nullable=False),
        sa.Column("party_id", sa.Integer(), nullable=False, index=True),
        sa.Column("entry_type", sa.String(10), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("source_type", sa.String(30), nullable=False),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("deleted_by_user_id", sa.Integer(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("ledger_entry_deletions")
