import datetime as dt
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base
from .timeutil import utcnow as _now

QTY = Numeric(12, 3)
MONEY = Numeric(12, 2)
NOTE = String(500)


class Fish(Base):
    __tablename__ = "fish"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Supplier(Base):
    __tablename__ = "supplier"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(150), unique=True)
    phone: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Hotel(Base):
    __tablename__ = "hotel"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(150), unique=True)
    phone: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    rates: Mapped[list["HotelRate"]] = relationship(back_populates="hotel", cascade="all, delete-orphan")


class HotelRate(Base):
    __tablename__ = "hotel_rate"
    __table_args__ = (UniqueConstraint("hotel_id", "fish_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    hotel_id: Mapped[int] = mapped_column(ForeignKey("hotel.id", ondelete="CASCADE"))
    fish_id: Mapped[int] = mapped_column(ForeignKey("fish.id"))
    rate: Mapped[Decimal] = mapped_column(MONEY)
    hotel: Mapped[Hotel] = relationship(back_populates="rates")
    fish: Mapped[Fish] = relationship()


class Journal(Base):
    __tablename__ = "journal"
    id: Mapped[int] = mapped_column(primary_key=True)
    business_date: Mapped[dt.date] = mapped_column(Date, unique=True)
    status: Mapped[str] = mapped_column(String(10), default="open", index=True)  # open | closed
    cash_amount: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    upi_amount: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    closed_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    note: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    openings: Mapped[list["OpeningStock"]] = relationship(back_populates="journal", cascade="all, delete-orphan")
    closings: Mapped[list["ClosingStock"]] = relationship(back_populates="journal", cascade="all, delete-orphan")
    events: Mapped[list["JournalEvent"]] = relationship(
        back_populates="journal", cascade="all, delete-orphan", order_by="JournalEvent.id")


class JournalEvent(Base):
    """Opened / closed / reopened log, with the reason given for a reopen."""

    __tablename__ = "journal_event"
    id: Mapped[int] = mapped_column(primary_key=True)
    journal_id: Mapped[int] = mapped_column(ForeignKey("journal.id", ondelete="CASCADE"), index=True)
    event: Mapped[str] = mapped_column(String(20))  # opened | closed | reopened
    reason: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    journal: Mapped[Journal] = relationship(back_populates="events")


class OpeningStock(Base):
    """Only explicitly confirmed rows (confirmed=True) are real opening stock.
    Rows with confirmed=False are legacy placeholders from older versions: kept, never counted."""

    __tablename__ = "opening_stock"
    __table_args__ = (UniqueConstraint("journal_id", "fish_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    journal_id: Mapped[int] = mapped_column(ForeignKey("journal.id", ondelete="CASCADE"))
    fish_id: Mapped[int] = mapped_column(ForeignKey("fish.id"))
    quantity: Mapped[Optional[Decimal]] = mapped_column(QTY, nullable=True)  # owner-confirmed
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    journal: Mapped[Journal] = relationship(back_populates="openings")
    fish: Mapped[Fish] = relationship()


class ClosingStock(Base):
    __tablename__ = "closing_stock"
    __table_args__ = (UniqueConstraint("journal_id", "fish_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    journal_id: Mapped[int] = mapped_column(ForeignKey("journal.id", ondelete="CASCADE"))
    fish_id: Mapped[int] = mapped_column(ForeignKey("fish.id"))
    quantity: Mapped[Decimal] = mapped_column(QTY)
    # Normal-customer rate used when the day was closed. Frozen: later rate changes never touch it.
    normal_rate: Mapped[Optional[Decimal]] = mapped_column(MONEY, nullable=True)
    rate_source: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # day_override | default | none
    journal: Mapped[Journal] = relationship(back_populates="closings")
    fish: Mapped[Fish] = relationship()


class PurchaseBill(Base):
    """One supplier bill with several fish lines and ONE bill-level payment made now."""

    __tablename__ = "purchase_bill"
    id: Mapped[int] = mapped_column(primary_key=True)
    journal_id: Mapped[int] = mapped_column(ForeignKey("journal.id"), index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("supplier.id"), index=True)
    paid_now: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    payment_mode: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now, onupdate=_now)
    journal: Mapped[Journal] = relationship()
    supplier: Mapped[Supplier] = relationship()
    lines: Mapped[list["Purchase"]] = relationship(
        back_populates="bill", cascade="all, delete-orphan", order_by="Purchase.id")
    payment: Mapped[Optional["SupplierPayment"]] = relationship(
        back_populates="bill", uselist=False, cascade="all, delete-orphan")


class Purchase(Base):
    __tablename__ = "purchase"
    id: Mapped[int] = mapped_column(primary_key=True)
    journal_id: Mapped[int] = mapped_column(ForeignKey("journal.id"), index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("supplier.id"), index=True)
    fish_id: Mapped[int] = mapped_column(ForeignKey("fish.id"))
    quantity: Mapped[Decimal] = mapped_column(QTY)
    rate: Mapped[Decimal] = mapped_column(MONEY)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    # Single purchases: payment made with this purchase. Bill lines: always 0 (the payment belongs to the bill).
    paid_now: Mapped[Decimal] = mapped_column(MONEY, default=Decimal("0"))
    payment_mode: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    due_created: Mapped[Decimal] = mapped_column(MONEY)
    bill_id: Mapped[Optional[int]] = mapped_column(ForeignKey("purchase_bill.id", ondelete="CASCADE"),
                                                   nullable=True, index=True)
    note: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    created_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime, default=_now, nullable=True)
    updated_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime, default=_now, onupdate=_now, nullable=True)
    journal: Mapped[Journal] = relationship()
    supplier: Mapped[Supplier] = relationship()
    fish: Mapped[Fish] = relationship()
    bill: Mapped[Optional[PurchaseBill]] = relationship(back_populates="lines")
    payment: Mapped[Optional["SupplierPayment"]] = relationship(
        back_populates="purchase", uselist=False, cascade="all, delete-orphan"
    )


class SupplierPayment(Base):
    """Immediate (purchase_id or bill_id set) and later (both NULL) payments to suppliers."""

    __tablename__ = "supplier_payment"
    id: Mapped[int] = mapped_column(primary_key=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("supplier.id"), index=True)
    journal_id: Mapped[Optional[int]] = mapped_column(ForeignKey("journal.id"), nullable=True)
    purchase_id: Mapped[Optional[int]] = mapped_column(ForeignKey("purchase.id", ondelete="CASCADE"), nullable=True)
    bill_id: Mapped[Optional[int]] = mapped_column(ForeignKey("purchase_bill.id", ondelete="CASCADE"),
                                                   nullable=True, index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    payment_mode: Mapped[str] = mapped_column(String(10))
    payment_date: Mapped[dt.date] = mapped_column(Date, index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    note: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    supplier: Mapped[Supplier] = relationship()
    purchase: Mapped[Optional[Purchase]] = relationship(back_populates="payment")
    bill: Mapped[Optional[PurchaseBill]] = relationship(back_populates="payment")


class HotelSale(Base):
    __tablename__ = "hotel_sale"
    id: Mapped[int] = mapped_column(primary_key=True)
    journal_id: Mapped[int] = mapped_column(ForeignKey("journal.id"), index=True)
    hotel_id: Mapped[int] = mapped_column(ForeignKey("hotel.id"), index=True)
    fish_id: Mapped[int] = mapped_column(ForeignKey("fish.id"))
    quantity: Mapped[Decimal] = mapped_column(QTY)
    rate: Mapped[Decimal] = mapped_column(MONEY)  # actual rate used at time of sale
    rate_overridden: Mapped[bool] = mapped_column(Boolean, default=False)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    batch_ref: Mapped[Optional[str]] = mapped_column(String(36), nullable=True, index=True)  # lines of one bill
    note: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    created_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime, default=_now, nullable=True)
    updated_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime, default=_now, onupdate=_now, nullable=True)
    journal: Mapped[Journal] = relationship()
    hotel: Mapped[Hotel] = relationship()
    fish: Mapped[Fish] = relationship()


class HotelPayment(Base):
    __tablename__ = "hotel_payment"
    id: Mapped[int] = mapped_column(primary_key=True)
    hotel_id: Mapped[int] = mapped_column(ForeignKey("hotel.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    payment_mode: Mapped[str] = mapped_column(String(10))
    payment_date: Mapped[dt.date] = mapped_column(Date, index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    note: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    hotel: Mapped[Hotel] = relationship()


class HotelOpeningBalance(Base):
    """Balance owed by a hotel before the app was used. Separate entry, not a sale."""

    __tablename__ = "hotel_opening_balance"
    id: Mapped[int] = mapped_column(primary_key=True)
    hotel_id: Mapped[int] = mapped_column(ForeignKey("hotel.id"), unique=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    balance_date: Mapped[dt.date] = mapped_column(Date)


class SupplierOpeningBalance(Base):
    """Balance owed to a supplier before the app was used. Separate entry, not a purchase."""

    __tablename__ = "supplier_opening_balance"
    id: Mapped[int] = mapped_column(primary_key=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("supplier.id"), unique=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    balance_date: Mapped[dt.date] = mapped_column(Date)


# ---------- normal-customer (walk-in) rates ----------
class NormalRate(Base):
    """Append-only history of the DEFAULT walk-in rate per fish.
    Rate on date D = newest row with effective_from <= D (highest id wins a tie)."""

    __tablename__ = "normal_rate"
    __table_args__ = (CheckConstraint("rate > 0", name="ck_normal_rate_positive"),
                      Index("ix_normal_rate_fish_eff", "fish_id", "effective_from"))
    id: Mapped[int] = mapped_column(primary_key=True)
    fish_id: Mapped[int] = mapped_column(ForeignKey("fish.id"))
    rate: Mapped[Decimal] = mapped_column(MONEY)
    effective_from: Mapped[dt.date] = mapped_column(Date)
    note: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    fish: Mapped[Fish] = relationship()


class NormalDayRate(Base):
    """Rate for ONE business day. Beats the default for that day only. Changes are kept in audit_log."""

    __tablename__ = "normal_day_rate"
    __table_args__ = (UniqueConstraint("fish_id", "business_date"), CheckConstraint("rate > 0", name="ck_day_rate_positive"))
    id: Mapped[int] = mapped_column(primary_key=True)
    fish_id: Mapped[int] = mapped_column(ForeignKey("fish.id"))
    business_date: Mapped[dt.date] = mapped_column(Date, index=True)
    rate: Mapped[Decimal] = mapped_column(MONEY)
    note: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now, onupdate=_now)
    fish: Mapped[Fish] = relationship()


# ---------- daily money records ----------
class Expense(Base):
    __tablename__ = "expense"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_expense_positive"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    expense_date: Mapped[dt.date] = mapped_column(Date, index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    category: Mapped[Optional[str]] = mapped_column(String(60), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    payment_mode: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


class SavingsEntry(Base):
    """Owner's savings account. Not tied to any journal. deposit = money put in, withdrawal = taken out."""

    __tablename__ = "savings_entry"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_savings_positive"),
                      CheckConstraint("entry_type in ('deposit','withdrawal')", name="ck_savings_type"))
    id: Mapped[int] = mapped_column(primary_key=True)
    entry_date: Mapped[dt.date] = mapped_column(Date, index=True)
    entry_type: Mapped[str] = mapped_column(String(12), default="deposit")
    amount: Mapped[Decimal] = mapped_column(MONEY)
    payment_mode: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    note: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now, onupdate=_now)


# ---------- infrastructure ----------
class IdempotencyRecord(Base):
    """Result of a request that carried an Idempotency-Key. Written in the SAME transaction as the
    business change, so a key exists if and only if its change was committed."""

    __tablename__ = "idempotency_record"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(128), unique=True)
    endpoint: Mapped[str] = mapped_column(String(300))  # "POST /api/v1/purchases"
    request_hash: Mapped[str] = mapped_column(String(64))
    status_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    response_body: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now, index=True)


class AuditLog(Base):
    """What a record looked like before it was edited or deleted, and why."""

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_entity", "entity", "entity_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    entity: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(20))  # update | delete | close | reopen
    reason: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    before: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON
    after: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now, index=True)


class OwnerAccount(Base):
    """The single shop owner login."""

    __tablename__ = "owner_account"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(100), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    token_version: Mapped[int] = mapped_column(default=1)  # bump to invalidate all access tokens


class RefreshToken(Base):
    __tablename__ = "refresh_token"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("owner_account.id", ondelete="CASCADE"))
    jti: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    revoked_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)


# ---------- udhar (credit given to a person, paid back later) ----------
class UdharEntry(Base):
    """Money lent/credit given to a person on a date. Paid back (fully or in parts) through UdharPayment.
    Not tied to a journal; shown in the money of the day it was given (entry_date)."""

    __tablename__ = "udhar_entry"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_udhar_positive"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    person_name: Mapped[str] = mapped_column(String(150), index=True)
    phone: Mapped[Optional[str]] = mapped_column(String(30), nullable=True)
    entry_date: Mapped[dt.date] = mapped_column(Date, index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    note: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now, onupdate=_now)
    payments: Mapped[list["UdharPayment"]] = relationship(
        back_populates="udhar", cascade="all, delete-orphan", order_by="UdharPayment.id")


class UdharPayment(Base):
    __tablename__ = "udhar_payment"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_udhar_payment_positive"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    udhar_id: Mapped[int] = mapped_column(ForeignKey("udhar_entry.id", ondelete="CASCADE"), index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    payment_mode: Mapped[str] = mapped_column(String(10))  # cash | upi
    payment_date: Mapped[dt.date] = mapped_column(Date, index=True)
    note: Mapped[Optional[str]] = mapped_column(NOTE, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=_now)
    udhar: Mapped[UdharEntry] = relationship(back_populates="payments")
