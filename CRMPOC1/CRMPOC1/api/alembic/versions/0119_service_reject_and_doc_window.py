"""service requests: final rejection, and the 48-hour window for customer documents

Revision ID: 0119_service_reject_window
Revises: 0118_wider_contact_columns
"""
import sqlalchemy as sa
from alembic import op

revision = "0119_service_reject_window"
down_revision = "0118_wider_contact_columns"
branch_labels = None
depends_on = None

COLUMNS = ("rejected_at", "doc_expires_at", "doc_reminder1_at", "doc_reminder2_at", "doc_expired_at")


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("service_requests")}
    for name in COLUMNS:
        if name not in have:
            op.add_column("service_requests", sa.Column(name, sa.DateTime(timezone=True), nullable=True))
    if "rejected_at" not in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("installation_requests")}:
        op.add_column("installation_requests", sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for name in COLUMNS:
        op.drop_column("service_requests", name)
    op.drop_column("installation_requests", "rejected_at")
