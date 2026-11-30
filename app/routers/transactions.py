import datetime as dt
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import idempotency as idem
from .. import models as m
from .. import schemas as s
from .. import services as svc
from ..database import get_db

router = APIRouter(tags=["transactions"])

ReasonQ = Query(None, max_length=500, description="Why this record is being deleted (kept in the audit log)")


# ---------- purchases ----------
@router.post("/purchases", response_model=s.PurchaseOut, status_code=201)
def create_purchase(body: s.PurchaseIn, request: Request, db: Session = Depends(get_db)):
    return idem.run(db, request, body, 201, lambda: svc.purchase_out(svc.create_purchase(db, body)))


@router.post("/purchases/batch", response_model=s.PurchaseBillOut, status_code=201)
def create_purchase_batch(body: s.PurchaseBatchIn, request: Request, db: Session = Depends(get_db)):
    """One supplier bill, many fish lines, ONE paid_now. All lines and the payment are saved together or not at all."""
    return idem.run(db, request, body, 201, lambda: svc.bill_out(svc.create_purchase_batch(db, body)))


@router.get("/purchases", response_model=s.PurchaseList)
def list_purchases(
    journal_id: Optional[int] = None, supplier_id: Optional[int] = None,
    from_date: Optional[dt.date] = None, to_date: Optional[dt.date] = None, db: Session = Depends(get_db),
):
    q = select(m.Purchase).order_by(m.Purchase.id)
    if journal_id is not None:
        q = q.where(m.Purchase.journal_id == journal_id)
    if supplier_id is not None:
        q = q.where(m.Purchase.supplier_id == supplier_id)
    if from_date or to_date:
        q = q.join(m.Journal, m.Journal.id == m.Purchase.journal_id)
        q = svc._date_filters(q, m.Journal.business_date, from_date, to_date)
    return svc.purchase_list(db.scalars(q).all())


@router.get("/purchases/{purchase_id}", response_model=s.PurchaseOut)
def get_purchase(purchase_id: int, db: Session = Depends(get_db)):
    return svc.purchase_out(svc.get_or_404(db, m.Purchase, purchase_id, "Purchase"))


def _update_purchase(purchase_id: int, body: s.PurchaseUpdate, request: Request, db: Session):
    def work():
        p = svc.get_or_404(db, m.Purchase, purchase_id, "Purchase")
        svc.update_purchase(db, p, body)
        return svc.purchase_out(p)

    return idem.run(db, request, body, 200, work)


@router.put("/purchases/{purchase_id}", response_model=s.PurchaseOut)
def update_purchase(purchase_id: int, body: s.PurchaseUpdate, request: Request, db: Session = Depends(get_db)):
    return _update_purchase(purchase_id, body, request, db)


@router.patch("/purchases/{purchase_id}", response_model=s.PurchaseOut)
def patch_purchase(purchase_id: int, body: s.PurchaseUpdate, request: Request, db: Session = Depends(get_db)):
    return _update_purchase(purchase_id, body, request, db)


@router.delete("/purchases/{purchase_id}", status_code=204)
def delete_purchase(purchase_id: int, request: Request, reason: Optional[str] = ReasonQ, db: Session = Depends(get_db)):
    def work():
        svc.delete_purchase(db, svc.get_or_404(db, m.Purchase, purchase_id, "Purchase"), reason)

    return idem.run(db, request, None, 204, work)


# ---------- purchase bills ----------
@router.get("/purchase-bills", response_model=list[s.PurchaseBillOut])
def list_purchase_bills(journal_id: Optional[int] = None, supplier_id: Optional[int] = None,
                        db: Session = Depends(get_db)):
    q = select(m.PurchaseBill).order_by(m.PurchaseBill.id)
    if journal_id is not None:
        q = q.where(m.PurchaseBill.journal_id == journal_id)
    if supplier_id is not None:
        q = q.where(m.PurchaseBill.supplier_id == supplier_id)
    return [svc.bill_out(b) for b in db.scalars(q)]


@router.get("/purchase-bills/{bill_id}", response_model=s.PurchaseBillOut)
def get_purchase_bill(bill_id: int, db: Session = Depends(get_db)):
    return svc.bill_out(svc.get_or_404(db, m.PurchaseBill, bill_id, "Purchase bill"))


@router.put("/purchase-bills/{bill_id}", response_model=s.PurchaseBillOut)
def update_purchase_bill(bill_id: int, body: s.PurchaseBillUpdate, request: Request, db: Session = Depends(get_db)):
    def work():
        b = svc.get_or_404(db, m.PurchaseBill, bill_id, "Purchase bill")
        svc.update_purchase_bill(db, b, body)
        return svc.bill_out(b)

    return idem.run(db, request, body, 200, work)


@router.delete("/purchase-bills/{bill_id}", status_code=204)
def delete_purchase_bill(bill_id: int, request: Request, reason: Optional[str] = ReasonQ, db: Session = Depends(get_db)):
    def work():
        svc.delete_purchase_bill(db, svc.get_or_404(db, m.PurchaseBill, bill_id, "Purchase bill"), reason)

    return idem.run(db, request, None, 204, work)


# ---------- hotel sales ----------
@router.post("/hotel-sales", response_model=s.HotelSaleOut, status_code=201)
def create_sale(body: s.HotelSaleIn, request: Request, db: Session = Depends(get_db)):
    return idem.run(db, request, body, 201, lambda: svc.hotel_sale_out(svc.create_hotel_sale(db, body)))


@router.post("/hotel-sales/batch", response_model=s.HotelSaleBatchOut, status_code=201)
def create_sale_batch(body: s.HotelSaleBatchIn, request: Request, db: Session = Depends(get_db)):
    """One hotel bill, many fish lines. Every line is checked against stock (earlier lines included); all or nothing."""
    return idem.run(db, request, body, 201, lambda: svc.hotel_sale_batch_out(svc.create_hotel_sale_batch(db, body)))


@router.get("/hotel-sales", response_model=s.HotelSaleList)
def list_sales(
    journal_id: Optional[int] = None, hotel_id: Optional[int] = None,
    from_date: Optional[dt.date] = None, to_date: Optional[dt.date] = None, db: Session = Depends(get_db),
):
    q = select(m.HotelSale).order_by(m.HotelSale.id)
    if journal_id is not None:
        q = q.where(m.HotelSale.journal_id == journal_id)
    if hotel_id is not None:
        q = q.where(m.HotelSale.hotel_id == hotel_id)
    if from_date or to_date:
        q = q.join(m.Journal, m.Journal.id == m.HotelSale.journal_id)
        q = svc._date_filters(q, m.Journal.business_date, from_date, to_date)
    return svc.hotel_sale_list(db.scalars(q).all())


@router.get("/hotel-sales/batches/{batch_ref}", response_model=s.HotelSaleBatchOut)
def get_sale_batch(batch_ref: str, db: Session = Depends(get_db)):
    lines = db.scalars(select(m.HotelSale).where(m.HotelSale.batch_ref == batch_ref).order_by(m.HotelSale.id)).all()
    if not lines:
        raise svc.not_found("Hotel sale batch", batch_ref)
    return svc.hotel_sale_batch_out(lines)


@router.delete("/hotel-sales/batches/{batch_ref}", status_code=204)
def delete_sale_batch(batch_ref: str, request: Request, reason: Optional[str] = ReasonQ, db: Session = Depends(get_db)):
    def work():
        svc.delete_hotel_sale_batch(db, batch_ref, reason)

    return idem.run(db, request, None, 204, work)


@router.get("/hotel-sales/{sale_id}", response_model=s.HotelSaleOut)
def get_sale(sale_id: int, db: Session = Depends(get_db)):
    return svc.hotel_sale_out(svc.get_or_404(db, m.HotelSale, sale_id, "Hotel sale"))


def _update_sale(sale_id: int, body: s.HotelSaleUpdate, request: Request, db: Session):
    def work():
        x = svc.get_or_404(db, m.HotelSale, sale_id, "Hotel sale")
        svc.update_hotel_sale(db, x, body)
        return svc.hotel_sale_out(x)

    return idem.run(db, request, body, 200, work)


@router.put("/hotel-sales/{sale_id}", response_model=s.HotelSaleOut)
def update_sale(sale_id: int, body: s.HotelSaleUpdate, request: Request, db: Session = Depends(get_db)):
    return _update_sale(sale_id, body, request, db)


@router.patch("/hotel-sales/{sale_id}", response_model=s.HotelSaleOut)
def patch_sale(sale_id: int, body: s.HotelSaleUpdate, request: Request, db: Session = Depends(get_db)):
    return _update_sale(sale_id, body, request, db)


@router.delete("/hotel-sales/{sale_id}", status_code=204)
def delete_sale(sale_id: int, request: Request, reason: Optional[str] = ReasonQ, db: Session = Depends(get_db)):
    def work():
        svc.delete_hotel_sale(db, svc.get_or_404(db, m.HotelSale, sale_id, "Hotel sale"), reason)

    return idem.run(db, request, None, 204, work)


# ---------- supplier payments (independent of purchases) ----------
@router.post("/supplier-payments", response_model=s.SupplierPaymentOut, status_code=201)
def create_supplier_payment(body: s.SupplierPaymentIn, request: Request, db: Session = Depends(get_db)):
    return idem.run(db, request, body, 201, lambda: svc.supplier_payment_out(svc.create_supplier_payment(db, body)))


@router.get("/supplier-payments", response_model=list[s.SupplierPaymentOut])
def list_supplier_payments(
    supplier_id: Optional[int] = None, from_date: Optional[dt.date] = None, to_date: Optional[dt.date] = None,
    later_only: bool = False, db: Session = Depends(get_db),
):
    q = select(m.SupplierPayment).order_by(m.SupplierPayment.payment_date, m.SupplierPayment.id)
    if supplier_id is not None:
        q = q.where(m.SupplierPayment.supplier_id == supplier_id)
    if from_date:
        q = q.where(m.SupplierPayment.payment_date >= from_date)
    if to_date:
        q = q.where(m.SupplierPayment.payment_date <= to_date)
    if later_only:
        q = q.where(m.SupplierPayment.purchase_id.is_(None), m.SupplierPayment.bill_id.is_(None))
    return [svc.supplier_payment_out(p) for p in db.scalars(q)]


def _later_payment(db, payment_id):
    p = svc.get_or_404(db, m.SupplierPayment, payment_id, "Supplier payment")
    if p.purchase_id is not None or p.bill_id is not None:
        raise svc.conflict("This payment was made with a purchase. Edit the purchase (or its bill) instead.",
                           "immediate_payment")
    return p


@router.put("/supplier-payments/{payment_id}", response_model=s.SupplierPaymentOut)
def update_supplier_payment(payment_id: int, body: s.SupplierPaymentIn, request: Request, db: Session = Depends(get_db)):
    def work():
        p = _later_payment(db, payment_id)
        svc.update_supplier_payment(db, p, body)
        return svc.supplier_payment_out(p)

    return idem.run(db, request, body, 200, work)


@router.delete("/supplier-payments/{payment_id}", status_code=204)
def delete_supplier_payment(payment_id: int, request: Request, reason: Optional[str] = ReasonQ,
                            db: Session = Depends(get_db)):
    def work():
        svc.delete_supplier_payment(db, _later_payment(db, payment_id), reason)

    return idem.run(db, request, None, 204, work)


# ---------- hotel payments ----------
@router.post("/hotel-payments", response_model=s.HotelPaymentOut, status_code=201)
def create_hotel_payment(body: s.HotelPaymentIn, request: Request, db: Session = Depends(get_db)):
    return idem.run(db, request, body, 201, lambda: svc.hotel_payment_out(svc.create_hotel_payment(db, body)))


@router.get("/hotel-payments", response_model=list[s.HotelPaymentOut])
def list_hotel_payments(
    hotel_id: Optional[int] = None, from_date: Optional[dt.date] = None, to_date: Optional[dt.date] = None,
    db: Session = Depends(get_db),
):
    q = select(m.HotelPayment).order_by(m.HotelPayment.payment_date, m.HotelPayment.id)
    if hotel_id is not None:
        q = q.where(m.HotelPayment.hotel_id == hotel_id)
    if from_date:
        q = q.where(m.HotelPayment.payment_date >= from_date)
    if to_date:
        q = q.where(m.HotelPayment.payment_date <= to_date)
    return [svc.hotel_payment_out(p) for p in db.scalars(q)]


@router.put("/hotel-payments/{payment_id}", response_model=s.HotelPaymentOut)
def update_hotel_payment(payment_id: int, body: s.HotelPaymentIn, request: Request, db: Session = Depends(get_db)):
    def work():
        p = svc.get_or_404(db, m.HotelPayment, payment_id, "Hotel payment")
        svc.update_hotel_payment(db, p, body)
        return svc.hotel_payment_out(p)

    return idem.run(db, request, body, 200, work)


@router.delete("/hotel-payments/{payment_id}", status_code=204)
def delete_hotel_payment(payment_id: int, request: Request, reason: Optional[str] = ReasonQ,
                         db: Session = Depends(get_db)):
    def work():
        svc.delete_hotel_payment(db, svc.get_or_404(db, m.HotelPayment, payment_id, "Hotel payment"), reason)

    return idem.run(db, request, None, 204, work)
