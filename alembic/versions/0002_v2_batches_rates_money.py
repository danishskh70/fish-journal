"""v2: bills, batches, normal rates, expenses, savings, idempotency, audit, notes

Only ADDS things (tables, nullable columns, indexes). No existing row is changed or deleted.

Revision ID: 0002
Revises: 0001
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0002"
down_revision: Union[str, Sequence[str], None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MONEY = sa.Numeric(12, 2)
NOTE = sa.String(500)


def upgrade() -> None:
    op.create_table(
        "purchase_bill",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("journal_id", sa.Integer(), sa.ForeignKey("journal.id"), nullable=False),
        sa.Column("supplier_id", sa.Integer(), sa.ForeignKey("supplier.id"), nullable=False),
        sa.Column("paid_now", MONEY, nullable=False),
        sa.Column("payment_mode", sa.String(10), nullable=True),
        sa.Column("note", NOTE, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_purchase_bill_journal_id", "purchase_bill", ["journal_id"])
    op.create_index("ix_purchase_bill_supplier_id", "purchase_bill", ["supplier_id"])

    op.create_table(
        "journal_event",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("journal_id", sa.Integer(), sa.ForeignKey("journal.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event", sa.String(20), nullable=False),
        sa.Column("reason", NOTE, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_journal_event_journal_id", "journal_event", ["journal_id"])

    op.create_table(
        "normal_rate",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fish_id", sa.Integer(), sa.ForeignKey("fish.id"), nullable=False),
        sa.Column("rate", MONEY, nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("note", NOTE, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("rate > 0", name="ck_normal_rate_positive"),
    )
    op.create_index("ix_normal_rate_fish_eff", "normal_rate", ["fish_id", "effective_from"])

    op.create_table(
        "normal_day_rate",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fish_id", sa.Integer(), sa.ForeignKey("fish.id"), nullable=False),
        sa.Column("business_date", sa.Date(), nullable=False),
        sa.Column("rate", MONEY, nullable=False),
        sa.Column("note", NOTE, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("fish_id", "business_date"),
        sa.CheckConstraint("rate > 0", name="ck_day_rate_positive"),
    )
    op.create_index("ix_normal_day_rate_business_date", "normal_day_rate", ["business_date"])

    op.create_table(
        "expense",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("expense_date", sa.Date(), nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("category", sa.String(60), nullable=True),
        sa.Column("description", sa.String(200), nullable=True),
        sa.Column("payment_mode", sa.String(10), nullable=True),
        sa.Column("note", NOTE, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("amount > 0", name="ck_expense_positive"),
    )
    op.create_index("ix_expense_expense_date", "expense", ["expense_date"])

    op.create_table(
        "savings_entry",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column("entry_type", sa.String(12), nullable=False),
        sa.Column("amount", MONEY, nullable=False),
        sa.Column("payment_mode", sa.String(10), nullable=True),
        sa.Column("note", NOTE, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("amount > 0", name="ck_savings_positive"),
        sa.CheckConstraint("entry_type in ('deposit','withdrawal')", name="ck_savings_type"),
    )
    op.create_index("ix_savings_entry_entry_date", "savings_entry", ["entry_date"])

    op.create_table(
        "idempotency_record",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key", sa.String(128), nullable=False, unique=True),
        sa.Column("endpoint", sa.String(300), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("response_body", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_idempotency_record_created_at", "idempotency_record", ["created_at"])

    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("entity", sa.String(40), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("reason", NOTE, nullable=True),
        sa.Column("before", sa.Text(), nullable=True),
        sa.Column("after", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_audit_entity", "audit_log", ["entity", "entity_id"])
    op.create_index("ix_audit_log_created_at", "audit_log", ["created_at"])

    with op.batch_alter_table("journal") as b:
        b.add_column(sa.Column("note", NOTE, nullable=True))
        b.create_index("ix_journal_status", ["status"])

    with op.batch_alter_table("closing_stock") as b:
        b.add_column(sa.Column("normal_rate", MONEY, nullable=True))
        b.add_column(sa.Column("rate_source", sa.String(20), nullable=True))

    with op.batch_alter_table("purchase") as b:
        b.add_column(sa.Column("bill_id", sa.Integer(), nullable=True))
        b.add_column(sa.Column("note", NOTE, nullable=True))
        b.add_column(sa.Column("created_at", sa.DateTime(), nullable=True))
        b.add_column(sa.Column("updated_at", sa.DateTime(), nullable=True))
        b.create_foreign_key("fk_purchase_bill", "purchase_bill", ["bill_id"], ["id"], ondelete="CASCADE")
        b.create_index("ix_purchase_bill_id", ["bill_id"])
        b.create_index("ix_purchase_journal_id", ["journal_id"])
        b.create_index("ix_purchase_supplier_id", ["supplier_id"])

    with op.batch_alter_table("supplier_payment") as b:
        b.add_column(sa.Column("bill_id", sa.Integer(), nullable=True))
        b.add_column(sa.Column("note", NOTE, nullable=True))
        b.create_foreign_key("fk_supplier_payment_bill", "purchase_bill", ["bill_id"], ["id"], ondelete="CASCADE")
        b.create_index("ix_supplier_payment_bill_id", ["bill_id"])
        b.create_index("ix_supplier_payment_supplier_id", ["supplier_id"])
        b.create_index("ix_supplier_payment_payment_date", ["payment_date"])

    with op.batch_alter_table("hotel_sale") as b:
        b.add_column(sa.Column("batch_ref", sa.String(36), nullable=True))
        b.add_column(sa.Column("note", NOTE, nullable=True))
        b.add_column(sa.Column("created_at", sa.DateTime(), nullable=True))
        b.add_column(sa.Column("updated_at", sa.DateTime(), nullable=True))
        b.create_index("ix_hotel_sale_batch_ref", ["batch_ref"])
        b.create_index("ix_hotel_sale_journal_id", ["journal_id"])
        b.create_index("ix_hotel_sale_hotel_id", ["hotel_id"])

    with op.batch_alter_table("hotel_payment") as b:
        b.add_column(sa.Column("note", NOTE, nullable=True))
        b.create_index("ix_hotel_payment_hotel_id", ["hotel_id"])
        b.create_index("ix_hotel_payment_payment_date", ["payment_date"])

    with op.batch_alter_table("refresh_token") as b:
        b.add_column(sa.Column("revoked_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("refresh_token") as b:
        b.drop_column("revoked_at")
    with op.batch_alter_table("hotel_payment") as b:
        b.drop_index("ix_hotel_payment_payment_date")
        b.drop_index("ix_hotel_payment_hotel_id")
        b.drop_column("note")
    with op.batch_alter_table("hotel_sale") as b:
        b.drop_index("ix_hotel_sale_hotel_id")
        b.drop_index("ix_hotel_sale_journal_id")
        b.drop_index("ix_hotel_sale_batch_ref")
        for c in ("updated_at", "created_at", "note", "batch_ref"):
            b.drop_column(c)
    with op.batch_alter_table("supplier_payment") as b:
        b.drop_index("ix_supplier_payment_payment_date")
        b.drop_index("ix_supplier_payment_supplier_id")
        b.drop_index("ix_supplier_payment_bill_id")
        b.drop_constraint("fk_supplier_payment_bill", type_="foreignkey")
        b.drop_column("note")
        b.drop_column("bill_id")
    with op.batch_alter_table("purchase") as b:
        b.drop_index("ix_purchase_supplier_id")
        b.drop_index("ix_purchase_journal_id")
        b.drop_index("ix_purchase_bill_id")
        b.drop_constraint("fk_purchase_bill", type_="foreignkey")
        for c in ("updated_at", "created_at", "note", "bill_id"):
            b.drop_column(c)
    with op.batch_alter_table("closing_stock") as b:
        b.drop_column("rate_source")
        b.drop_column("normal_rate")
    with op.batch_alter_table("journal") as b:
        b.drop_index("ix_journal_status")
        b.drop_column("note")
    for t in ("audit_log", "idempotency_record", "savings_entry", "expense", "normal_day_rate", "normal_rate",
              "journal_event", "purchase_bill"):
        op.drop_table(t)
