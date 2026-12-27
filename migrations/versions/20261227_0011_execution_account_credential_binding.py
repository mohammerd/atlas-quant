"""Bind mandate-authorized orders to the exact exchange credential fingerprint."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261227_0011"
down_revision = "20261227_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "execution_orders",
        sa.Column("account_credential_fingerprint", sa.String(length=64), nullable=True),
    )
    op.create_check_constraint(
        "ck_execution_orders_account_credential_fingerprint",
        "execution_orders",
        "account_credential_fingerprint IS NULL OR length(account_credential_fingerprint) = 64",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_execution_orders_account_credential_fingerprint",
        "execution_orders",
        type_="check",
    )
    op.drop_column("execution_orders", "account_credential_fingerprint")
