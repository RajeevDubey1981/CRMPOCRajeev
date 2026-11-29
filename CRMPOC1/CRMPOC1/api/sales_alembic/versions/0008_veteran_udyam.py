"""sales: campaign application fields on the lead, and the per-board campaign links

Revision ID: 0008_veteran_udyam
Revises: 0007_lead_csd_tier
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0008_veteran_udyam"
down_revision: Union[str, Sequence[str], None] = "0007_lead_csd_tier"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = [
    ("campaign", sa.String(60)), ("application_ref", sa.String(30)), ("application_key", sa.String(64)),
    ("link_code", sa.String(40)), ("applicant_category", sa.String(80)), ("premises", sa.String(40)),
    ("investment_range", sa.String(60)), ("requested_dealer_type", sa.String(30)), ("id_type", sa.String(60)),
    ("id_last4", sa.String(4)), ("id_sealed", sa.Text()), ("consent_version", sa.String(20)),
    ("consent_at", sa.DateTime(timezone=True)), ("application_stage", sa.String(30)),
    ("briefing_at", sa.String(60)), ("stock_ready_at", sa.DateTime(timezone=True)), ("stock_ready_by", sa.Integer()), ("stock_ready_ref", sa.String(120)), ("dealer_registration_id", sa.Integer()), ("dealer_registration_no", sa.String(50)), ("approval_ref", sa.String(120)), ("approval_by", sa.Integer()), ("approval_at", sa.DateTime(timezone=True)), ("stage_reason", sa.String(300)),
]
BOOLS = ["consent_callback", "consent_whatsapp", "territory_review"]


def upgrade() -> None:
    bind = op.get_bind()
    have = {c["name"] for c in sa.inspect(bind).get_columns("sales_lead")}
    for name, kind in COLUMNS:
        if name not in have:
            op.add_column("sales_lead", sa.Column(name, kind, nullable=True))
    for name in BOOLS:
        if name not in have:
            op.add_column("sales_lead", sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()))
    for col in ("campaign", "application_key", "link_code", "application_stage"):
        op.create_index(f"ix_sales_lead_{col}", "sales_lead", [col])
    op.create_index("uq_sales_lead_application_ref", "sales_lead", ["application_ref"], unique=True)
    if "sales_army_payment" not in sa.inspect(bind).get_table_names():
        op.create_table(
            "sales_army_payment",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("lead_id", sa.Integer(), sa.ForeignKey("sales_lead.id", ondelete="CASCADE"), nullable=False, index=True),
            sa.Column("kind", sa.String(10), nullable=False),
            sa.Column("amount", sa.Numeric(14, 2), nullable=False),
            sa.Column("received_on", sa.Date(), nullable=False),
            sa.Column("mode", sa.String(20)),
            sa.Column("reference", sa.String(120)),
            sa.Column("receipt_no", sa.String(60), nullable=False),
            sa.Column("invoice_no", sa.String(60)),
            sa.Column("note", sa.String(300)),
            sa.Column("status", sa.String(12), nullable=False, server_default="recorded"),
            sa.Column("recorded_by", sa.Integer()),
            sa.Column("recorded_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("verified_by", sa.Integer()),
            sa.Column("verified_at", sa.DateTime(timezone=True)),
            sa.Column("reject_reason", sa.String(300)),
            sa.Column("refund_amount", sa.Numeric(14, 2)),
            sa.Column("refunded_at", sa.DateTime(timezone=True)),
            sa.Column("refund_ref", sa.String(120)),
        )
    if "sales_army_message" not in sa.inspect(bind).get_table_names():
        op.create_table(
            "sales_army_message",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("lead_id", sa.Integer(), sa.ForeignKey("sales_lead.id", ondelete="CASCADE"), nullable=False, index=True),
            sa.Column("event", sa.String(20), nullable=False),
            sa.Column("channel", sa.String(20), nullable=False, server_default="whatsapp"),
            sa.Column("status", sa.String(12), nullable=False),
            sa.Column("detail", sa.String(300)),
            sa.Column("at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.UniqueConstraint("lead_id", "event", name="uq_army_message_lead_event"),
        )
    if "sales_otp" not in sa.inspect(bind).get_table_names():
        op.create_table(
            "sales_otp",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("purpose", sa.String(30), nullable=False, index=True),
            sa.Column("phone", sa.String(30), nullable=False, index=True),
            sa.Column("code_hash", sa.String(64), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("sent_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("verified_at", sa.DateTime(timezone=True)),
        )
    if "sales_campaign_link" not in sa.inspect(bind).get_table_names():
        op.create_table(
            "sales_campaign_link",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("campaign", sa.String(60), nullable=False, index=True),
            sa.Column("code", sa.String(40), nullable=False, unique=True),
            sa.Column("label", sa.String(120), nullable=False),
            sa.Column("source", sa.String(100), nullable=False),
            sa.Column("state", sa.String(100)),
            sa.Column("district", sa.String(100)),
            sa.Column("owner_user_id", sa.Integer()),
            sa.Column("fallback_user_id", sa.Integer()),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )


def downgrade() -> None:
    op.drop_table("sales_campaign_link")
    op.drop_table("sales_otp")
    op.drop_table("sales_army_message")
    op.drop_table("sales_army_payment")
    for col in ("application_stage", "link_code", "application_key", "campaign"):
        op.drop_index(f"ix_sales_lead_{col}", table_name="sales_lead")
    op.drop_index("uq_sales_lead_application_ref", table_name="sales_lead")
    for name in BOOLS + [n for n, _ in COLUMNS]:
        op.drop_column("sales_lead", name)
