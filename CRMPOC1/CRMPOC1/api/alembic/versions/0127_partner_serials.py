"""Add partner integrations, dealer mappings, and OEM serial block state.

Revision ID: 0127_partner_serials
Revises: 0126_ledger_duplicate_checked
"""

import sqlalchemy as sa
from alembic import op

revision = "0127_partner_serials"
down_revision = "0126_ledger_duplicate_checked"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("order_items", sa.Column("stock_status", sa.String(16), server_default="available", nullable=False))
    op.add_column("order_items", sa.Column("blocked_at", sa.DateTime(timezone=True)))
    op.add_column("order_items", sa.Column("blocked_by_dealer_code", sa.String(50)))
    op.add_column("order_items", sa.Column("unblocked_at", sa.DateTime(timezone=True)))
    op.create_table(
        "partner_integrations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_table(
        "partner_integration_dealers",
        sa.Column("integration_id", sa.Integer(), sa.ForeignKey("partner_integrations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("vendor_id", sa.Integer(), sa.ForeignKey("vendors.id", ondelete="CASCADE"), primary_key=True),
    )
    op.create_table(
        "partner_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("integration_id", sa.Integer(), sa.ForeignKey("partner_integrations.id"), nullable=False),
        sa.Column("secret_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("abilities", sa.JSON(), nullable=False),
        sa.Column("issued_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_partner_tokens_integration_id", "partner_tokens", ["integration_id"])
    op.create_table(
        "oem_dealer_mappings",
        sa.Column("code", sa.String(50), primary_key=True),
        sa.Column("vendor_id", sa.Integer(), sa.ForeignKey("vendors.id", ondelete="CASCADE"), nullable=False, unique=True),
    )


def downgrade() -> None:
    op.drop_table("oem_dealer_mappings")
    op.drop_index("ix_partner_tokens_integration_id", table_name="partner_tokens")
    op.drop_table("partner_tokens")
    op.drop_table("partner_integration_dealers")
    op.drop_table("partner_integrations")
    op.drop_column("order_items", "unblocked_at")
    op.drop_column("order_items", "blocked_by_dealer_code")
    op.drop_column("order_items", "blocked_at")
    op.drop_column("order_items", "stock_status", mssql_drop_default=True)
