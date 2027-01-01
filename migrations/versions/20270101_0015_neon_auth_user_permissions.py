"""Grant the runtime API role the minimum Neon Auth user read access.

Revision ID: 20270101_0015
Revises: 20261231_0014
"""
from __future__ import annotations

from alembic import op

revision = "20270101_0015"
down_revision = "20261231_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Neon Auth is PostgreSQL-specific. Keep SQLite migration tests portable.
    if op.get_context().dialect.name != "postgresql":
        return

    # Atlas verifies Neon Auth accounts through this branch-local user record.
    # Keep access column-scoped: the API does not need other auth profile fields.
    op.execute("GRANT USAGE ON SCHEMA neon_auth TO atlas_api")
    op.execute(
        'GRANT SELECT (id, email, name, "emailVerified", banned) '
        'ON TABLE neon_auth."user" TO atlas_api'
    )


def downgrade() -> None:
    if op.get_context().dialect.name != "postgresql":
        return

    op.execute(
        'REVOKE SELECT (id, email, name, "emailVerified", banned) '
        'ON TABLE neon_auth."user" FROM atlas_api'
    )
    op.execute("REVOKE USAGE ON SCHEMA neon_auth FROM atlas_api")
