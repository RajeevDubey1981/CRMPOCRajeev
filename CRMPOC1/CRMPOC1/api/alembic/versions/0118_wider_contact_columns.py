"""wider contact columns: a customer or consignee often gives two numbers ("98xxxxxx01,99xxxxxx02")

Revision ID: 0118_wider_contact_columns
Revises: 0117_field_photos_installation
"""
import sqlalchemy as sa
from alembic import op

revision = "0118_wider_contact_columns"
down_revision = "0117_field_photos_installation"
branch_labels = None
depends_on = None

COLUMNS = [
    ("orders", "customer_contact", True),
    ("order_consignee_addresses", "contact", True),
    ("installation_requests", "contact_number", False),
    ("claims", "customer_contact", True),
]


def upgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return  # sqlite does not enforce the length
    insp = sa.inspect(op.get_bind())
    for table, column, nullable in COLUMNS:
        if table in insp.get_table_names() and column in {c["name"] for c in insp.get_columns(table)}:
            op.alter_column(table, column, existing_type=sa.String(20), type_=sa.String(100), existing_nullable=nullable)


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    for table, column, nullable in COLUMNS:
        op.alter_column(table, column, existing_type=sa.String(100), type_=sa.String(20), existing_nullable=nullable)
