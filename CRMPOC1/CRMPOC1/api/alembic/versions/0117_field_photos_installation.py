"""field_photos: photos taken against a whole installation request (vendor, call-centre, any type)

Revision ID: 0117_field_photos_installation
Revises: 0116_web_orders
"""
import sqlalchemy as sa
from alembic import op

revision = "0117_field_photos_installation"
down_revision = "0116_web_orders"
branch_labels = None
depends_on = None


def upgrade() -> None:
    cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("field_photos")}
    if "installation_request_id" in cols:
        return
    op.add_column("field_photos", sa.Column("installation_request_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_field_photos_installation_request", "field_photos", "installation_requests", ["installation_request_id"], ["id"])
    op.create_index("ix_field_photos_installation_request_id", "field_photos", ["installation_request_id"])


def downgrade() -> None:
    op.drop_index("ix_field_photos_installation_request_id", table_name="field_photos")
    op.drop_constraint("fk_field_photos_installation_request", "field_photos", type_="foreignkey")
    op.drop_column("field_photos", "installation_request_id")
