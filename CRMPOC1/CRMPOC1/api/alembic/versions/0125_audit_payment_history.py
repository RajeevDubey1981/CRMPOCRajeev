"""Audit can open Payment History (to check the payment proof when someone asks for verification)

Revision ID: 0125_audit_payment_history
Revises: 0124_ledger_entry_removal
"""
import sqlalchemy as sa
from alembic import op

revision = "0125_audit_payment_history"
down_revision = "0124_ledger_entry_removal"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    role_id = bind.execute(sa.text("SELECT id FROM roles WHERE LOWER(name) = 'audit'")).scalar()
    if role_id is None:
        return
    row = bind.execute(sa.text("SELECT id FROM permissions WHERE role_id = :r AND module = 'payments' AND sub_module IS NULL"), {"r": role_id}).first()
    if row is None:
        bind.execute(sa.text(
            "INSERT INTO permissions (role_id, module, sub_module, can_view, can_create, can_edit, can_delete, can_export) "
            "VALUES (:r, 'payments', NULL, 1, 0, 0, 0, 0)"), {"r": role_id})
    else:
        bind.execute(sa.text("UPDATE permissions SET can_view = 1 WHERE id = :i"), {"i": row[0]})


def downgrade() -> None:
    pass
