"""Add email confirmation, account actions, MFA and deletion records."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "account_uuid",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
    )
    op.create_unique_constraint("uq_users_account_uuid", "users", ["account_uuid"])
    op.add_column(
        "users",
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "account_actions",
        sa.Column("nonce", sa.String(43), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deliver_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("user_id", "purpose", name="uq_account_action_purpose"),
    )
    op.create_index("ix_account_actions_expires_at", "account_actions", ["expires_at"])
    op.create_index("ix_account_actions_deliver_at", "account_actions", ["deliver_at"])
    op.create_table(
        "mfa_credentials",
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("secret", sa.LargeBinary(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("last_step", sa.Integer(), nullable=True),
        sa.Column("recovery_hashes", ARRAY(sa.String(64)), nullable=False),
    )
    op.create_table(
        "deleted_accounts",
        sa.Column("account_uuid", sa.Uuid(), primary_key=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("deleted_accounts")
    op.drop_table("mfa_credentials")
    op.drop_table("account_actions")
    op.drop_constraint("uq_users_account_uuid", "users", type_="unique")
    op.drop_column("users", "email_verified_at")
    op.drop_column("users", "account_uuid")
