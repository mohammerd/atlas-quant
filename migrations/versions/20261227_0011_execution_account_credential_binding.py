"""Bind mandate-authorized orders to the exact exchange credential fingerprint."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261227_0011"
down_revision = "20261227_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("execution_orders") as batch:
        batch.add_column(
            sa.Column("account_credential_fingerprint", sa.String(length=64), nullable=True)
        )
        batch.create_check_constraint(
            "ck_execution_orders_account_credential_fingerprint",
            "account_credential_fingerprint IS NULL OR length(account_credential_fingerprint) = 64",
        )


def downgrade() -> None:
    with op.batch_alter_table("execution_orders") as batch:
        batch.drop_constraint(
            "ck_execution_orders_account_credential_fingerprint",
            type_="check",
        )
        batch.drop_column("account_credential_fingerprint")
