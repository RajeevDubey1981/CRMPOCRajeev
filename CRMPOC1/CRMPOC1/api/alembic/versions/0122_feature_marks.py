"""NEW feature mark: login count on users and dismissals

Revision ID: 0122_feature_marks
Revises: 0121_vendor_expense_requests
"""
import sqlalchemy as sa
from alembic import op

revision = "0122_feature_marks"
down_revision = "0121_vendor_expense_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    if "login_count" not in [c["name"] for c in insp.get_columns("users")]:
        op.add_column("users", sa.Column("login_count", sa.Integer(), nullable=False, server_default="0"))
    if "user_feature_dismissals" not in insp.get_table_names():
        op.create_table(
            "user_feature_dismissals",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False, index=True),
            sa.Column("feature", sa.String(60), nullable=False),
            sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
            sa.UniqueConstraint("user_id", "feature", name="uq_user_feature_dismissal"),
        )


def downgrade() -> None:
    op.drop_table("user_feature_dismissals")
    op.drop_column("users", "login_count")
