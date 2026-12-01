"""udhar: credit given to people and its repayments (adds two tables only)

Revision ID: 0003
Revises: 0002
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: Union[str, Sequence[str], None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MONEY = sa.Numeric(12, 2)
NOTE = sa.String(500)


def upgrade() -> None:
    op.create_table(
        "udhar_entry",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("person_name", sa.String(150), nullable=False),
        sa.Column("phone", sa.String(30), nullable=True),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("note", NOTE, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("amount > 0", name="ck_udhar_positive"),
    )
    op.create_index("ix_udhar_entry_person_name", "udhar_entry", ["person_name"])
    op.create_index("ix_udhar_entry_entry_date", "udhar_entry", ["entry_date"])
    op.create_table(
        "udhar_payment",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("udhar_id", sa.Integer(), sa.ForeignKey("udhar_entry.id", ondelete="CASCADE"), nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("payment_mode", sa.String(10), nullable=False),
        sa.Column("payment_date", sa.Date(), nullable=False),
        sa.Column("note", NOTE, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("amount > 0", name="ck_udhar_payment_positive"),
    )
    op.create_index("ix_udhar_payment_udhar_id", "udhar_payment", ["udhar_id"])
    op.create_index("ix_udhar_payment_payment_date", "udhar_payment", ["payment_date"])


def downgrade() -> None:
    op.drop_table("udhar_payment")
    op.drop_table("udhar_entry")
