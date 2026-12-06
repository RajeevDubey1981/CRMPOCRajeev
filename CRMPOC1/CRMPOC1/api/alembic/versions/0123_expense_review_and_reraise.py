"""extra delivery / other expense: Sub Admin / Admin check before the vendor, re-raise; vendor expense skips Audit

Revision ID: 0123_expense_review_and_reraise
Revises: 0122_feature_marks
"""
import sqlalchemy as sa
from alembic import op

revision = "0123_expense_review_and_reraise"
down_revision = "0122_feature_marks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    have = {c["name"] for c in insp.get_columns("vendor_expense_approvals")}
    cols = [
        ("review_decision", sa.String(20)), ("reviewed_by_user_id", sa.Integer()), ("reviewed_at", sa.DateTime(timezone=True)),
        ("review_note", sa.Text()), ("reraised_from_id", sa.Integer()), ("reraised_as_id", sa.Integer()), ("reraise_amended", sa.Boolean()),
    ]
    for name, typ in cols:
        if name not in have:
            op.add_column("vendor_expense_approvals", sa.Column(name, typ, nullable=True))
    # vendor-raised expenses no longer pass through Audit: anything waiting at the Audit stage goes to the Admin
    op.execute("UPDATE vendor_expense_requests SET stage = 3 WHERE status = 'Pending' AND stage = 2")


def downgrade() -> None:
    for name in ("reraise_amended", "reraised_as_id", "reraised_from_id", "review_note", "reviewed_at", "reviewed_by_user_id", "review_decision"):
        op.drop_column("vendor_expense_approvals", name)
