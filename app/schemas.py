import datetime as dt
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any, Optional

from pydantic import BaseModel, Field, PlainSerializer, field_validator

from .timeutil import today

_S = PlainSerializer(lambda v: float(v), return_type=float, when_used="json")


def _utc_iso(v: dt.datetime) -> str:
    if v.tzinfo is None:
        v = v.replace(tzinfo=dt.timezone.utc)
    return v.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


UtcDT = Annotated[dt.datetime, PlainSerializer(_utc_iso, return_type=str, when_used="json")]  # always '...Z'
Num = Annotated[Decimal, _S]  # output number (JSON number, not string)
PosQty = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=3), _S]
NonNegQty = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=3), _S]
PosMoney = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2), _S]
NonNegMoney = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2), _S]
Note = Annotated[Optional[str], Field(default=None, max_length=500)]
Reason = Annotated[Optional[str], Field(default=None, max_length=500)]
IdemKey = Annotated[str, Field(min_length=8, max_length=128)]


class PaymentMode(str, Enum):
    cash = "cash"
    upi = "upi"


def _clean(v: str) -> str:
    v = v.strip()
    if not v:
        raise ValueError("must not be empty")
    return v


def _blank_to_none(v):
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


# ---------- masters ----------
class FishIn(BaseModel):
    name: str = Field(max_length=100)
    _c = field_validator("name")(_clean)


class FishPatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=100)
    is_active: Optional[bool] = None


class FishOut(BaseModel):
    id: int
    name: str
    is_active: bool


class PartyIn(BaseModel):
    name: str = Field(max_length=150)
    phone: Optional[str] = Field(default=None, max_length=30)
    opening_balance: NonNegMoney = Decimal("0")  # existing outstanding amount; default zero
    opening_balance_date: dt.date = Field(default_factory=today)
    _c = field_validator("name")(_clean)


class OpeningBalanceIn(BaseModel):
    amount: NonNegMoney
    balance_date: dt.date = Field(default_factory=today)


class OpeningBalanceOut(BaseModel):
    amount: Num
    balance_date: Optional[dt.date]


class PartyPatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=150)
    phone: Optional[str] = Field(default=None, max_length=30)
    is_active: Optional[bool] = None


class SupplierOut(BaseModel):
    id: int
    name: str
    phone: Optional[str]
    is_active: bool
    opening_balance: Num
    opening_balance_date: Optional[dt.date]


class RateIn(BaseModel):
    rate: PosMoney


class RateOut(BaseModel):
    fish_id: int
    fish_name: str
    rate: Num


class HotelOut(BaseModel):
    id: int
    name: str
    phone: Optional[str]
    is_active: bool
    opening_balance: Num
    opening_balance_date: Optional[dt.date]
    rates: list[RateOut]


# ---------- normal-customer rates ----------
class NormalRateIn(BaseModel):
    rate: PosMoney
    effective_from: dt.date = Field(default_factory=today)
    note: Note = None


class NormalDayRateIn(BaseModel):
    rate: PosMoney
    note: Note = None


class NormalDayRateItem(BaseModel):
    fish_id: int
    rate: PosMoney
    note: Note = None


class NormalDayRatesIn(BaseModel):
    rates: list[NormalDayRateItem] = Field(min_length=1, max_length=200)


class NormalRateOut(BaseModel):
    fish_id: int
    fish_name: str
    rate: Optional[Num]
    source: str  # day_override | default | none
    effective_from: Optional[dt.date]  # date the default took effect (day_override: the day itself)
    is_carried_over: bool  # True = an older default is being reused; ask the owner to confirm today's rate


class NormalRateHistoryRow(BaseModel):
    id: int
    kind: str  # default | day_override
    rate: Num
    effective_date: dt.date
    note: Optional[str]
    created_at: UtcDT


class NormalRateHistory(BaseModel):
    fish_id: int
    fish_name: str
    current: NormalRateOut
    history: list[NormalRateHistoryRow]


class NormalRatesForDate(BaseModel):
    business_date: dt.date
    rates: list[NormalRateOut]
    needs_confirmation: list[int]  # fish ids whose rate is carried over or missing


# ---------- journal ----------
class JournalCreate(BaseModel):
    business_date: Optional[dt.date] = None
    note: Note = None


class JournalPatch(BaseModel):
    note: Note = None


class OpeningItem(BaseModel):
    fish_id: int
    quantity: Optional[NonNegQty] = None  # omitted -> accept suggested value


class OpeningIn(BaseModel):
    items: list[OpeningItem] = Field(default_factory=list)
    accept_all_suggestions: bool = False  # confirm every suggestion from yesterday's closing in one call


class ClosingItem(BaseModel):
    fish_id: int
    quantity: NonNegQty


class ClosingIn(BaseModel):
    stocks: list[ClosingItem] = Field(default_factory=list)  # [] is valid when no fish was introduced
    cash_amount: NonNegMoney
    upi_amount: NonNegMoney
    note: Note = None


class ReopenIn(BaseModel):
    confirm: bool = False
    reason: Reason = None


class StockRow(BaseModel):
    fish_id: int
    fish_name: str
    previous_closing: Optional[Num]
    suggested_opening: Optional[Num]
    opening_quantity: Optional[Num]  # effective opening: confirmed qty, or 0 for purchase-only fish
    opening_confirmed: bool
    opening_source: str  # confirmed | purchase_only | legacy
    purchased: Num
    available: Optional[Num]
    hotel_sold: Num
    normal_customer: Optional[Num]
    remaining: Optional[Num]
    current_stock: Optional[Num]
    normal_rate: Optional[Num] = None
    normal_rate_source: Optional[str] = None
    normal_customer_value: Optional[Num] = None


class StockTotals(BaseModel):
    previous_closing: Optional[Num]
    opening_quantity: Optional[Num]
    purchased: Optional[Num]
    available: Optional[Num]
    hotel_sold: Optional[Num]
    normal_customer: Optional[Num]
    remaining: Optional[Num]
    normal_customer_value: Optional[Num] = None


class StockOut(BaseModel):
    rows: list[StockRow]
    totals: StockTotals


class OpeningSuggestion(BaseModel):
    fish_id: int
    fish_name: str
    quantity: Num
    confirmed: bool  # owner already confirmed an opening for this fish today
    confirmed_quantity: Optional[Num]


class OpeningSuggestions(BaseModel):
    available: bool
    unavailable_reason: Optional[str]  # no_previous_journal | previous_journal_not_closed
    previous_journal_id: Optional[int]
    previous_business_date: Optional[dt.date]
    items: list[OpeningSuggestion]


# ---------- purchases ----------
class PurchaseUpdate(BaseModel):
    """Partial update: send only what changes. Omitted = keep."""

    supplier_id: Optional[int] = None
    fish_id: Optional[int] = None
    quantity: Optional[PosQty] = None
    rate: Optional[PosMoney] = None
    paid_now: Optional[NonNegMoney] = None
    payment_mode: Optional[PaymentMode] = None
    note: Note = None
    reason: Reason = None


class PurchaseIn(BaseModel):
    journal_id: int
    supplier_id: int
    fish_id: int
    quantity: PosQty
    rate: PosMoney
    paid_now: NonNegMoney = Decimal("0")
    payment_mode: Optional[PaymentMode] = None
    note: Note = None


class PurchaseOut(BaseModel):
    id: int
    journal_id: int
    business_date: dt.date
    supplier_id: int
    supplier_name: str
    fish_id: int
    fish_name: str
    quantity: Num
    rate: Num
    amount: Num
    paid_now: Num  # bill lines: 0 (the payment belongs to the bill)
    payment_mode: Optional[PaymentMode]
    due_created: Num  # bill lines: 0 (see the bill)
    bill_id: Optional[int] = None
    note: Optional[str] = None
    created_at: Optional[UtcDT] = None


class PurchaseLineIn(BaseModel):
    fish_id: int
    quantity: PosQty
    rate: PosMoney
    note: Note = None


class PurchaseBatchIn(BaseModel):
    journal_id: int
    supplier_id: int
    items: list[PurchaseLineIn] = Field(min_length=1, max_length=100)
    paid_now: NonNegMoney = Decimal("0")  # ONE payment for the whole bill
    payment_mode: Optional[PaymentMode] = None
    note: Note = None


class PurchaseLineUpdate(PurchaseLineIn):
    id: Optional[int] = None  # existing line to change; omit to add a new line


class PurchaseBillUpdate(BaseModel):
    """Partial update of a bill. If `items` is sent it is the FULL new list of lines:
    lines with an id are changed, lines without are added, existing lines not listed are removed."""

    items: Optional[list[PurchaseLineUpdate]] = Field(default=None, min_length=1, max_length=100)
    paid_now: Optional[NonNegMoney] = None
    payment_mode: Optional[PaymentMode] = None
    note: Note = None
    reason: Reason = None


class PurchaseBillOut(BaseModel):
    id: int
    journal_id: int
    business_date: dt.date
    supplier_id: int
    supplier_name: str
    lines: list[PurchaseOut]
    total_quantity: Num
    amount: Num
    paid_now: Num
    payment_mode: Optional[PaymentMode]
    due_created: Num
    note: Optional[str]
    created_at: UtcDT


class PurchaseTotals(BaseModel):
    total_quantity: Num
    total_amount: Num
    total_paid_now: Num
    total_due_created: Num


class PurchaseList(BaseModel):
    entries: list[PurchaseOut]  # every fish line, bill lines included
    bills: list[PurchaseBillOut]  # the bills those lines belong to
    totals: PurchaseTotals


# ---------- hotel sales ----------
class HotelSaleUpdate(BaseModel):
    """Partial update. `rate` omitted = keep the sale's rate; `rate: null` = back to the hotel's agreed rate."""

    hotel_id: Optional[int] = None
    fish_id: Optional[int] = None
    quantity: Optional[PosQty] = None
    rate: Optional[PosMoney] = None
    note: Note = None
    reason: Reason = None


class HotelSaleIn(BaseModel):
    journal_id: int
    hotel_id: int
    fish_id: int
    quantity: PosQty
    rate: Optional[PosMoney] = None  # omitted -> hotel's agreed rate
    note: Note = None


class HotelSaleLineIn(BaseModel):
    fish_id: int
    quantity: PosQty
    rate: Optional[PosMoney] = None
    note: Note = None


class HotelSaleBatchIn(BaseModel):
    journal_id: int
    hotel_id: int
    items: list[HotelSaleLineIn] = Field(min_length=1, max_length=100)


class HotelSaleOut(BaseModel):
    id: int
    journal_id: int
    business_date: dt.date
    hotel_id: int
    hotel_name: str
    fish_id: int
    fish_name: str
    quantity: Num
    rate: Num
    rate_overridden: bool
    amount: Num
    batch_ref: Optional[str] = None
    note: Optional[str] = None
    created_at: Optional[UtcDT] = None


class HotelSaleBatchOut(BaseModel):
    batch_ref: str
    journal_id: int
    business_date: dt.date
    hotel_id: int
    hotel_name: str
    lines: list[HotelSaleOut]
    total_quantity: Num
    total_amount: Num


class HotelSaleList(BaseModel):
    entries: list[HotelSaleOut]
    total_quantity: Num
    total_amount: Num


# ---------- payments ----------
class SupplierPaymentIn(BaseModel):
    supplier_id: int
    amount: PosMoney
    payment_mode: PaymentMode
    payment_date: dt.date = Field(default_factory=today)
    note: Note = None
    reason: Reason = None  # used on edits


class SupplierPaymentOut(BaseModel):
    id: int
    supplier_id: int
    supplier_name: str
    amount: Num
    payment_mode: PaymentMode
    payment_date: dt.date
    purchase_id: Optional[int]
    bill_id: Optional[int] = None
    is_immediate: bool
    note: Optional[str] = None
    created_at: Optional[UtcDT] = None


class HotelPaymentIn(BaseModel):
    hotel_id: int
    amount: PosMoney
    payment_mode: PaymentMode
    payment_date: dt.date = Field(default_factory=today)
    note: Note = None
    reason: Reason = None


class HotelPaymentOut(BaseModel):
    id: int
    hotel_id: int
    hotel_name: str
    amount: Num
    payment_mode: PaymentMode
    payment_date: dt.date
    note: Optional[str] = None
    created_at: Optional[UtcDT] = None


# ---------- expenses and savings ----------
class ExpenseIn(BaseModel):
    expense_date: dt.date = Field(default_factory=today)
    amount: PosMoney
    category: Optional[str] = Field(default=None, max_length=60)
    description: Optional[str] = Field(default=None, max_length=200)
    payment_mode: Optional[PaymentMode] = None
    note: Note = None
    _b = field_validator("category", "description", mode="before")(_blank_to_none)


class ExpenseUpdate(BaseModel):
    expense_date: Optional[dt.date] = None
    amount: Optional[PosMoney] = None
    category: Optional[str] = Field(default=None, max_length=60)
    description: Optional[str] = Field(default=None, max_length=200)
    payment_mode: Optional[PaymentMode] = None
    note: Note = None
    reason: Reason = None


class ExpenseOut(BaseModel):
    id: int
    expense_date: dt.date
    amount: Num
    category: Optional[str]
    description: Optional[str]
    payment_mode: Optional[PaymentMode]
    note: Optional[str]
    created_at: UtcDT
    updated_at: UtcDT


class ExpenseList(BaseModel):
    entries: list[ExpenseOut]
    total: Num


class SavingsType(str, Enum):
    deposit = "deposit"
    withdrawal = "withdrawal"


class SavingsIn(BaseModel):
    entry_date: dt.date = Field(default_factory=today)
    entry_type: SavingsType = SavingsType.deposit
    amount: PosMoney
    payment_mode: Optional[PaymentMode] = None
    note: Note = None


class SavingsUpdate(BaseModel):
    entry_date: Optional[dt.date] = None
    entry_type: Optional[SavingsType] = None
    amount: Optional[PosMoney] = None
    payment_mode: Optional[PaymentMode] = None
    note: Note = None
    reason: Reason = None


class SavingsOut(BaseModel):
    id: int
    entry_date: dt.date
    entry_type: SavingsType
    amount: Num
    payment_mode: Optional[PaymentMode]
    note: Optional[str]
    created_at: UtcDT
    updated_at: UtcDT


class SavingsList(BaseModel):
    entries: list[SavingsOut]
    deposits_total: Num
    withdrawals_total: Num
    balance: Num  # all deposits minus all withdrawals up to the end of the window (or today)


# ---------- udhar ----------
class UdharIn(BaseModel):
    person_name: str = Field(max_length=150)
    phone: Optional[str] = Field(default=None, max_length=30)
    entry_date: dt.date = Field(default_factory=today)
    amount: PosMoney
    note: Note = None
    _c = field_validator("person_name")(_clean)


class UdharUpdate(BaseModel):
    person_name: Optional[str] = Field(default=None, max_length=150)
    phone: Optional[str] = Field(default=None, max_length=30)
    entry_date: Optional[dt.date] = None
    amount: Optional[PosMoney] = None
    note: Note = None
    reason: Reason = None


class UdharPaymentIn(BaseModel):
    amount: PosMoney
    payment_mode: PaymentMode
    payment_date: dt.date = Field(default_factory=today)
    note: Note = None


class UdharPaymentUpdate(BaseModel):
    amount: Optional[PosMoney] = None
    payment_mode: Optional[PaymentMode] = None
    payment_date: Optional[dt.date] = None
    note: Note = None
    reason: Reason = None


class UdharSettleIn(BaseModel):
    """Pay the WHOLE remaining amount in one tap."""

    payment_mode: PaymentMode
    payment_date: dt.date = Field(default_factory=today)
    note: Note = None


class UdharPaymentOut(BaseModel):
    id: int
    udhar_id: int
    person_name: str
    amount: Num
    payment_mode: PaymentMode
    payment_date: dt.date
    note: Optional[str]
    created_at: UtcDT


class UdharOut(BaseModel):
    id: int
    person_name: str
    phone: Optional[str]
    entry_date: dt.date
    amount: Num
    paid: Num
    outstanding: Num
    status: str  # open | cleared
    cleared_on: Optional[dt.date]  # date of the payment that cleared it
    note: Optional[str]
    payments: list[UdharPaymentOut]
    created_at: UtcDT


class UdharList(BaseModel):
    entries: list[UdharOut]
    total_given: Num
    total_paid: Num
    total_outstanding: Num


class UdharPerson(BaseModel):
    person_name: str
    phone: Optional[str]
    total_given: Num
    total_paid: Num
    outstanding: Num
    open_count: int
    last_entry_date: dt.date


class UdharDay(BaseModel):
    """Udhar of one business day: credit given that day and repayments received that day."""

    given: list[UdharOut]
    received: list[UdharPaymentOut]
    given_total: Num
    received_total: Num
    outstanding_total: Num  # everything still owed to the shop (all days)


# ---------- journal detail ----------
class NormalQty(BaseModel):
    fish_id: int
    fish_name: str
    quantity: Num
    rate: Optional[Num] = None
    rate_source: Optional[str] = None
    value: Optional[Num] = None


class SalesRecord(BaseModel):
    hotel_sales: list[HotelSaleOut]
    total_hotel_quantity: Num
    total_hotel_amount: Num
    normal_customer: list[NormalQty]
    total_normal_customer_quantity: Optional[Num]


class MoneyRecord(BaseModel):
    cash_amount: Num
    upi_amount: Num
    total: Num


class FishRef(BaseModel):
    fish_id: int
    fish_name: str


class Reconciliation(BaseModel):
    """INFORMATION ONLY. Never blocks closing, never creates a receivable, never edits a ledger."""

    is_informational: bool = True
    sign_convention: str = "difference = sales_value - (cash + upi)"
    normal_customer_quantity: Num
    sales_value: Num  # normal-customer quantity x applicable rate, summed over fish
    sales_value_complete: bool  # False if some fish with walk-in sales has no rate
    missing_rate_fish: list[FishRef]
    cash_plus_upi: Num
    difference: Num  # positive: cash+upi is LESS than sales value; negative: MORE
    expenses_total: Num
    difference_after_expenses: Num  # (sales_value - expenses_total) - (cash + upi)
    udhar_given_total: Num = Decimal("0")  # credit given today: sold but money not received
    udhar_received_total: Num = Decimal("0")  # old udhar paid back today: money received, not today's sale
    difference_adjusted: Num = Decimal("0")  # (sales_value - expenses - udhar_given + udhar_received) - (cash + upi)
    note: str = "Informational difference only. It is not proof of missing money."


class MoneySummary(BaseModel):
    cash_amount: Optional[Num]
    upi_amount: Optional[Num]
    cash_plus_upi: Optional[Num]
    expenses_total: Num
    savings_deposits_total: Num
    savings_withdrawals_total: Num
    hotel_payments_received_total: Num
    udhar_given_total: Num = Decimal("0")
    udhar_received_total: Num = Decimal("0")
    supplier_payments_total: Num  # paid now with purchases + later payments dated this day
    reconciliation: Optional[Reconciliation]  # only for closed days (open days: see close-preview)


class Balance(BaseModel):
    id: int
    name: str
    outstanding: Num


class HotelInfo(BaseModel):
    sales_total: Num
    payments_received: list[HotelPaymentOut]
    outstanding_balances: list[Balance]


class SupplierInfo(BaseModel):
    paid_immediately_total: Num
    dues_created_total: Num
    later_payments: list[SupplierPaymentOut]
    outstanding_balances: list[Balance]


class JournalEventOut(BaseModel):
    event: str
    reason: Optional[str]
    created_at: UtcDT


class JournalDetail(BaseModel):
    id: int
    business_date: dt.date
    status: str
    closed_at: Optional[UtcDT]
    note: Optional[str] = None
    stock: StockOut
    opening_suggestions: OpeningSuggestions
    purchases: PurchaseList
    sales: SalesRecord
    money: Optional[MoneyRecord]
    money_summary: MoneySummary
    expenses: ExpenseList
    savings: SavingsList
    udhar: UdharDay
    hotel_info: HotelInfo
    supplier_info: SupplierInfo
    events: list[JournalEventOut]


class ProblemDetail(BaseModel):
    code: str
    message: str
    fish_id: Optional[int] = None


class ClosePreview(BaseModel):
    can_close: bool
    problems: list[str]
    problem_details: list[ProblemDetail]
    stock: StockOut
    sales_normal_customer: list[NormalQty]
    money: MoneyRecord
    reconciliation: Reconciliation


class HistoryRow(BaseModel):
    id: int
    business_date: dt.date
    status: str
    cash_amount: Optional[Num]
    upi_amount: Optional[Num]
    total_money: Optional[Num]
    note: Optional[str] = None


class OpenJournalRef(BaseModel):
    id: int
    business_date: dt.date


class OpenJournals(BaseModel):
    open_journals: list[OpenJournalRef]  # oldest first


# ---------- accounts ----------
class LedgerEntry(BaseModel):
    date: dt.date
    entry_type: str  # opening_balance | sale | purchase | immediate_payment | payment
    reference_id: int
    fish_id: Optional[int] = None
    fish_name: Optional[str] = None
    quantity: Optional[Num] = None
    rate: Optional[Num] = None
    amount: Num
    paid_now: Optional[Num] = None
    due_created: Optional[Num] = None
    payment_mode: Optional[PaymentMode] = None
    balance_change: Num
    running_balance: Num
    bill_id: Optional[int] = None
    batch_ref: Optional[str] = None
    note: Optional[str] = None


class Ledger(BaseModel):
    id: int
    name: str
    from_date: Optional[dt.date]
    to_date: Optional[dt.date]
    previous_balance: Num
    entries: list[LedgerEntry]
    closing_balance: Num


class MonthlyHotelSummary(BaseModel):
    hotel_id: int
    hotel_name: str
    year: int
    month: int
    opening_outstanding: Num
    fish_taken: Num
    payments_received: Num
    closing_outstanding: Num


class DashboardJournal(BaseModel):
    id: int
    business_date: dt.date
    status: str


class Dashboard(BaseModel):
    business_date: dt.date
    journal: Optional[DashboardJournal]
    open_journals: list[DashboardJournal]
    stock_overview: list[StockRow]
    hotel_outstanding_total: Num
    supplier_outstanding_total: Num
    hotels: list[Balance]
    suppliers: list[Balance]
    savings_balance: Num
    udhar_outstanding_total: Num = Decimal("0")


class AuditOut(BaseModel):
    id: int
    entity: str
    entity_id: int
    action: str
    reason: Optional[str]
    before: Optional[Any]
    after: Optional[Any]
    created_at: UtcDT


class Bootstrap(BaseModel):
    business_date: dt.date
    business_timezone: str
    fish: list[FishOut]
    suppliers: list[SupplierOut]
    hotels: list[HotelOut]
    normal_rates: NormalRatesForDate
    open_journals: list[OpenJournalRef]
    today_journal: Optional[DashboardJournal]
    dashboard: Dashboard
    savings_balance: Num
