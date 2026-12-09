"""The vendor/engineer Dr-Cr ledger. Two party types share one table (AccountLedgerEntry) and one
balance/overdue calculation; everything else here is just which party type a call is about.

Permissions: "vendor_ledger" and "engineer_ledger" are ordinary permission modules (Admin -> Roles),
can_view for read-only access, can_edit for setting an opening balance/payment cycle or adding an entry.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.account_ledger import AccountLedgerEntry, LedgerEntryDeletion, LedgerOpeningDateChange
from app.models.bank_statement import BankStatementImport, BankStatementLine
from app.models.courier import Courier
from app.models.order import Order, OrderItem
from app.models.pending_ledger_payment import PendingLedgerPayment
from app.models.user import User
from app.models.vendor import Vendor
from app.models.vendor_expense_approval import VendorExpenseApproval
from app.services.account_ledger import compute_balance, compute_oldest_unpaid_since, compute_overdue_days
from app.services.bank_statement_matching import match_description
from app.services.bank_statement_parser import parse_csv
from app.services.email_service import send_email
from app.services.file_service import persist_upload, validate_upload
from app.services.permissions import can_act_on
from app.services.role_access import is_service_team, is_system_admin, role_key

router = APIRouter(prefix="/api/ledger", tags=["account-ledger"])

PartyType = Literal["vendor", "engineer", "courier"]
MODULE_FOR = {"vendor": "vendor_ledger", "engineer": "engineer_ledger", "courier": "transporter_ledger"}


def _require(db: Session, user: User, party_type: PartyType, flag: str) -> None:
    if not can_act_on(db, user, MODULE_FOR[party_type], flag, None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot do this")


def _load_party(db: Session, party_type: PartyType, party_id: int):
    if party_type == "vendor":
        party = db.get(Vendor, party_id)
        if party is None or party.deleted_at is not None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Vendor not found")
    elif party_type == "courier":
        party = db.get(Courier, party_id)
        if party is None or party.deleted_at is not None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Courier not found")
    else:
        party = db.get(User, party_id)
        if party is None or party.deleted_at is not None or role_key(party.role) != "engineer":
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Engineer not found")
    return party


def _party_name(party, party_type: PartyType) -> str:
    if party_type == "vendor":
        return party.name_of_firm
    if party_type == "courier":
        return party.courier_name
    return party.name


def _party_name_safe(db: Session, party_type: str, party_id: int) -> str | None:
    if party_type == "vendor":
        v = db.get(Vendor, party_id)
        return v.name_of_firm if v else None
    if party_type == "courier":
        c = db.get(Courier, party_id)
        return c.courier_name if c else None
    u = db.get(User, party_id)
    return u.name if u else None


def _create_pending_payment(
    db: Session, *, party_type: str, party_id: int, amount: float, description: str,
    source_type: str, source_id: int | None, entry_date: date, raised_by_user_id: int,
) -> PendingLedgerPayment:
    """A debit Accounts/Accounts Manager just generated, held for Audit instead of posted straight away.
    Admin bypasses this (see is_system_admin checks at each call site) and still posts directly."""
    pending = PendingLedgerPayment(
        party_type=party_type, party_id=party_id, amount=amount, description=description,
        source_type=source_type, source_id=source_id, entry_date=entry_date,
        raised_by_user_id=raised_by_user_id, status="Pending",
    )
    db.add(pending)
    db.flush()
    return pending


def _post_pending_payment(db: Session, pending: PendingLedgerPayment) -> AccountLedgerEntry:
    """Audit approved it: write the real ledger debit now, and sync back to whatever raised it."""
    entry = AccountLedgerEntry(
        party_type=pending.party_type, party_id=pending.party_id,
        # a vendor's return reverses the OEM bill, which is a Debit, so it is a Credit
        entry_type="credit" if (pending.party_type == "vendor" and pending.source_type == "return") else "debit", amount=pending.amount,
        description=pending.description, source_type=pending.source_type, source_id=pending.source_id,
        entry_date=pending.entry_date, created_by_user_id=pending.raised_by_user_id,
    )
    entry.pending_payment_id = pending.id
    db.add(entry)
    db.flush()
    pending.posted_entry_id = entry.id
    if pending.source_type == "bank_statement" and pending.source_id:
        line = db.get(BankStatementLine, pending.source_id)
        if line is not None and line.pending_payment_id == pending.id:
            line.status = "posted"
            line.ledger_entry_id = entry.id
    return entry


def _pending_payment_out(db: Session, p: PendingLedgerPayment) -> dict:
    raiser = db.get(User, p.raised_by_user_id) if p.raised_by_user_id else None
    decider = db.get(User, p.decided_by_user_id) if p.decided_by_user_id else None
    return {
        "id": p.id, "party_type": p.party_type, "party_id": p.party_id,
        "party_name": _party_name_safe(db, p.party_type, p.party_id),
        "amount": float(p.amount), "description": p.description,
        "source_type": p.source_type, "source_id": p.source_id, "entry_date": p.entry_date,
        "raised_by_name": raiser.name if raiser else None,
        "status": p.status,
        "decided_by_name": decider.name if decider else None,
        "decided_at": p.decided_at, "decision_note": p.decision_note,
        "created_at": p.created_at,
    }


def _payment_status_for(db: Session, source_type: str, source_id: int) -> str | None:
    """Whether a would-be debit from this source has actually posted. None means either posted directly
    (Admin bypassed Audit) or no payment was ever raised for it."""
    pending = db.scalar(
        select(PendingLedgerPayment)
        .where(PendingLedgerPayment.source_type == source_type, PendingLedgerPayment.source_id == source_id)
        .order_by(PendingLedgerPayment.id.desc())
    )
    if pending is None:
        return None
    if pending.status == "Pending":
        return "Pending audit"
    if pending.status == "Approved":
        return "Posted"
    return "Rejected by audit"


def _entries(db: Session, party_type: PartyType, party_id: int) -> list[AccountLedgerEntry]:
    return list(db.scalars(
        select(AccountLedgerEntry)
        .where(AccountLedgerEntry.party_type == party_type, AccountLedgerEntry.party_id == party_id)
        .order_by(AccountLedgerEntry.entry_date, AccountLedgerEntry.id)
    ).all())


# Entries the system makes from an order or an approval are taken away at their source (the order, the
# approval), never here, so the ledger and what it came from cannot disagree. Opening balance has its own edit.
NOT_DELETABLE_SOURCES = {"opening", "oem_bill", "freight", "return_freight", "return", "job_payout",
                         "vendor_approved_expense", "vendor_expense_request"}


def _ref(text: str | None) -> str:
    return " ".join((text or "").lower().split())


def _duplicate_ids(entries: list[AccountLedgerEntry]) -> dict[int, str]:
    """Entries that look entered twice: same type, amount and day ("same_day"), or the same reference
    (description) with the same amount on any day ("same_reference"). Opening balances are left out."""
    found: dict[int, str] = {}
    seen_day: dict[tuple, int] = {}
    seen_ref: dict[tuple, int] = {}
    for e in entries:
        if e.source_type == "opening":
            continue
        amount = str(Decimal(str(e.amount)).quantize(Decimal("0.01")))
        for table, key, kind in (
            (seen_day, (e.entry_type, amount, e.entry_date), "same_day"),
            (seen_ref, (e.entry_type, amount, _ref(e.description)), "same_reference"),
        ):
            if key in table:
                for eid in (e.id, table[key]):
                    if found.get(eid) != "same_reference":
                        found[eid] = kind
            else:
                table[key] = e.id
    return found


def _entry_out(e: AccountLedgerEntry, duplicate: str | None = None, checkers: dict | None = None) -> dict:
    return {
        "possible_duplicate": duplicate,
        "duplicate_checked_by": (checkers or {}).get(e.duplicate_checked_by_user_id) if e.duplicate_checked_at else None,
        "duplicate_checked_at": e.duplicate_checked_at,
        "deletable": e.source_type not in NOT_DELETABLE_SOURCES,
        "id": e.id, "entry_date": e.entry_date, "entry_type": e.entry_type,
        "amount": float(e.amount), "description": e.description,
        "source_type": e.source_type, "source_id": e.source_id,
        "audited": bool(e.pending_payment_id), "audit_bypassed": bool(e.audit_bypassed),
    }


def _detail(db: Session, party_type: PartyType, party_id: int, party, can_edit: bool) -> dict:
    entries = _entries(db, party_type, party_id)
    dupes = _duplicate_ids(entries)
    checker_ids = {e.duplicate_checked_by_user_id for e in entries if e.duplicate_checked_at and e.duplicate_checked_by_user_id}
    checkers = {u.id: u.name for u in db.scalars(select(User).where(User.id.in_(checker_ids))).all()} if checker_ids else {}
    balance = compute_balance(entries)
    oldest_unpaid = compute_oldest_unpaid_since(entries)
    cycle_days = party.payment_cycle_days
    overdue_days = compute_overdue_days(oldest_unpaid, cycle_days)
    opening = next((e for e in entries if e.source_type == "opening"), None)
    location = None
    if party_type in ("engineer", "vendor"):
        state = getattr(party, "state", None)
        district = getattr(party, "district", None)
        pincode = getattr(party, "pincode", None) if party_type == "vendor" else None
        extra_pincodes = getattr(party, "extra_pincodes", None) if party_type == "engineer" else None
        if state or district or pincode or extra_pincodes:
            location = {
                "state": state, "district": district, "pincode": pincode, "extra_pincodes": extra_pincodes,
            }
    bank_details = None
    if party_type == "engineer" and can_edit and bool(party.bank_account_number):
        bank_details = {
            "bank_account_holder_name": party.bank_account_holder_name,
            "bank_name": party.bank_name,
            "bank_account_number": party.bank_account_number,
            "bank_ifsc": party.bank_ifsc,
            "bank_branch": party.bank_branch,
        }
    return {
        "party_type": party_type, "party_id": party_id, "name": _party_name(party, party_type),
        "payment_cycle_days": cycle_days,
        "opening_balance": float(opening.amount) if opening else None,
        "opening_balance_type": opening.entry_type if opening else None,
        "opening_balance_date": opening.entry_date if opening else None,
        "opening_balance_date_confirmed": bool(opening and opening.date_confirmed_at),
        "balance": float(balance),
        "total_credit": float(sum((Decimal(str(e.amount)) for e in entries if e.entry_type == "credit"), Decimal("0"))),
        "total_debit": float(sum((Decimal(str(e.amount)) for e in entries if e.entry_type == "debit"), Decimal("0"))),
        "oldest_unpaid_since": oldest_unpaid,
        "overdue_days": overdue_days,
        "can_edit": can_edit,
        "location": location,
        "bank_details": bank_details,
        "has_bank_details": bool(party.bank_account_number) if party_type == "engineer" else None,
        "entries": [_entry_out(e, dupes.get(e.id), checkers) for e in entries],
        "pending_payments": [
            _pending_payment_out(db, p) for p in db.scalars(
                select(PendingLedgerPayment)
                .where(
                    PendingLedgerPayment.party_type == party_type,
                    PendingLedgerPayment.party_id == party_id,
                    PendingLedgerPayment.status == "Pending",
                )
                .order_by(PendingLedgerPayment.created_at.desc())
            )
        ] if can_edit else [],
    }


def _block_vendor_and_engineer(user: User) -> None:
    """For a ledger view with no per-party "own row" to scope down to (couriers, the dashboard,
    pending returns) -- a vendor or engineer login has no legitimate reason to see it at all, no
    matter how its can_edit/can_view ticks happen to be set (security review)."""
    if role_key(user.role) in ("vendor", "engineer"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot view this")


def _enforce_self_scope(db: Session, user: User, party_type: PartyType, party_id: int) -> None:
    """A vendor or engineer account only ever gets their OWN party record here, never another's, no
    matter how the vendor_ledger/engineer_ledger can_view/can_edit flags on their role happen to be
    ticked -- those flags mean "sees the ledger module at all" (e.g. a vendor seeing their own raised
    expenses), not "sees every party's balance". Mirrors the self-scope check orders.py already does in
    _load_order (security review, 2026-10-27)."""
    role = role_key(user.role)
    if role == "vendor":
        vendor = db.scalar(select(Vendor).where(Vendor.email == user.email))
        if party_type != "vendor" or vendor is None or vendor.id != party_id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You can only view your own ledger")
    elif role == "engineer":
        if party_type != "engineer" or party_id != user.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "You can only view your own ledger")


def _can_coordinate_with_vendor(db: Session, user: User) -> bool:
    """Who may confirm a return's material receipt or raise a vendor-approval expense: Sales, Service,
    Accounts, or any internal role with at least view access to Orders -- never the vendor or engineer
    accounts themselves, since the whole point is that the VENDOR is the one being asked. Orders
    can_edit is too narrow here: Sales typically only has can_view on Orders in this CRM."""
    if role_key(user.role) in ("vendor", "engineer"):
        return False
    return can_act_on(db, user, "orders", "can_view", None)


def _order_unit_count(db: Session, order_id: int) -> int:
    total = db.scalar(select(func.sum(OrderItem.item_qty)).where(OrderItem.order_id == order_id))
    return int(total) if total else 1


def _oem_unit_price(order: Order) -> float | None:
    """Per-unit price for this order's OEM bill line, when both amount and qty are set -- drives the
    auto-calculated return amount in process_return below."""
    if order.oem_bill_amount is None or not order.oem_bill_qty:
        return None
    return float(order.oem_bill_amount) / order.oem_bill_qty


def _return_pending_out(db: Session, order: Order) -> dict:
    vendor = db.get(Vendor, order.vendor_id) if order.vendor_id else None
    confirmer = db.get(User, order.material_receipt_confirmed_by_user_id) if order.material_receipt_confirmed_by_user_id else None
    return {
        "order_id": order.id, "order_no": order.order_no, "status": order.status,
        "vendor_id": order.vendor_id, "vendor_name": vendor.name_of_firm if vendor else None,
        "customer_name": order.customer_name,
        "oem_bill_amount": float(order.oem_bill_amount) if order.oem_bill_amount is not None else None,
        "oem_bill_qty": order.oem_bill_qty,
        "oem_unit_price": _oem_unit_price(order),
        "unit_count": _order_unit_count(db, order.id),
        "suggested_return_amount": float(order.oem_bill_amount) if order.oem_bill_amount is not None else None,
        "material_receipt_confirmed_at": order.material_receipt_confirmed_at,
        "material_receipt_confirmed_by": confirmer.name if confirmer else None,
    }


@router.get("/returns/pending")
def list_pending_returns(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The Accounts dashboard's return/cancellation queue: every Returned or Cancelled order not yet
    processed. Nothing here has touched the vendor's ledger -- see process_return below."""
    if not can_act_on(db, user, "vendor_ledger", "can_edit", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot view this")
    _block_vendor_and_engineer(user)
    orders = db.scalars(
        select(Order)
        .where(Order.status.in_(["Returned", "Cancelled"]), Order.accounts_return_processed_at.is_(None), Order.deleted_at.is_(None))
        .order_by(Order.id.desc())
        .limit(200)
    ).all()
    return [_return_pending_out(db, o) for o in orders]


@router.post("/returns/{order_id}/confirm-receipt")
def confirm_material_receipt(order_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Sales or the Service Team tick this once the returned goods are physically back in hand. Accounts
    cannot debit the vendor for a return until this is done."""
    if not _can_coordinate_with_vendor(db, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot do this")
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None or order.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    if order.status not in ("Returned", "Cancelled"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Order is not Returned or Cancelled")
    order.material_receipt_confirmed_by_user_id = user.id
    order.material_receipt_confirmed_at = datetime.now(timezone.utc)
    db.commit()
    return _return_pending_out(db, order)


class ProcessReturnIn(BaseModel):
    return_amount: float = Field(ge=0, default=0)
    # Qty actually returned of this order's OEM bill line -- when set, return_amount is recomputed as
    # qty_returned * oem_unit_price (oem_bill_amount / oem_bill_qty) and the submitted return_amount
    # is ignored, so a partial return is never entered by hand.
    qty_returned: Optional[int] = Field(ge=1, default=None)
    return_charges_amount: float = Field(ge=0, default=0)
    note: str = Field(min_length=2)
    entry_date: Optional[date] = None


@router.post("/returns/{order_id}/process")
def process_return(
    order_id: int, body: ProcessReturnIn,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """Accounts debits the vendor for a processed return: the return amount and the return/courier
    charges post as two separate debits, never combined into one figure, per how this was designed."""
    if not can_act_on(db, user, "vendor_ledger", "can_edit", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot do this")
    # Locked for the rest of this request: two near-simultaneous "process this return" clicks (a
    # double-click, a retried request) both used to pass the accounts_return_processed_at check below
    # before either had committed, posting the same debit twice. The lock makes the second request wait
    # for the first to commit, so it sees the flag already set (security review, 2026-10-27).
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None or order.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    if order.status not in ("Returned", "Cancelled"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Order is not Returned or Cancelled")
    if order.material_receipt_confirmed_at is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Material receipt must be confirmed by Sales/Service first")
    if order.accounts_return_processed_at is not None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This return has already been processed")
    if order.vendor_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This order has no vendor to debit")

    return_amount = body.return_amount
    return_note_suffix = ""
    if body.qty_returned is not None:
        unit_price = _oem_unit_price(order)
        if unit_price is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "This order has no OEM Bill Amount/Qty to calculate a per-unit price from")
        if body.qty_returned > order.oem_bill_qty:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Qty Returned cannot exceed the bill's Qty ({order.oem_bill_qty})")
        return_amount = round(body.qty_returned * unit_price, 2)
        return_note_suffix = f" ({body.qty_returned} of {order.oem_bill_qty} units returned, @ {unit_price:.2f}/unit)"

    if return_amount <= 0 and body.return_charges_amount <= 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Enter a return amount, Qty Returned, or return charges")

    entry_date = body.entry_date or datetime.now(timezone.utc).date()
    ref = order.order_no or str(order.id)
    bypass = is_system_admin(user)

    def _post_or_queue(amount: float, description: str) -> None:
        if bypass:
            db.add(AccountLedgerEntry(
                party_type="vendor", party_id=order.vendor_id, entry_type="credit", amount=amount,
                description=description, source_type="return", source_id=order.id,
                entry_date=entry_date, created_by_user_id=user.id, audit_bypassed=True,
            ))
        else:
            _create_pending_payment(
                db, party_type="vendor", party_id=order.vendor_id, amount=amount, description=description,
                source_type="return", source_id=order.id, entry_date=entry_date, raised_by_user_id=user.id,
            )

    if return_amount > 0:
        _post_or_queue(return_amount, f"Order {ref} -- return amount{return_note_suffix}. {body.note}")
    if body.return_charges_amount > 0:
        _post_or_queue(body.return_charges_amount, f"Order {ref} -- return/courier charges. {body.note}")
    order.accounts_return_processed_at = datetime.now(timezone.utc)
    db.commit()
    return _return_pending_out(db, order)


def _vendor_expense_out(approval: VendorExpenseApproval, order: Order | None, vendor: Vendor | None, raised_by: User | None = None) -> dict:
    return {
        "id": approval.id, "order_id": approval.order_id, "order_no": order.order_no if order else None,
        "vendor_id": approval.vendor_id, "vendor_name": vendor.name_of_firm if vendor else None,
        "amount": float(approval.amount), "reason": approval.reason, "raised_by_type": approval.raised_by_type,
        "raised_by_name": raised_by.name if raised_by else None,
        "status": approval.status, "created_at": approval.created_at, "decided_at": approval.decided_at,
        "decision_note": approval.decision_note,
        "review_decision": approval.review_decision, "review_note": approval.review_note, "reviewed_at": approval.reviewed_at,
        "reraised_from_id": approval.reraised_from_id, "reraised_as_id": approval.reraised_as_id, "reraise_amended": approval.reraise_amended,
        "ref": f"EXD-{approval.id:04d}", "raised_by_user_id": approval.raised_by_user_id,
        "where": (
            "With Sub Admin / Admin" if approval.status == "Awaiting Approval"
            else "With the vendor" if approval.status == "Pending"
            else "Approved" if approval.status == "Approved"
            else ("Rejected by " + ("Sub Admin / Admin" if approval.review_decision == "Rejected" else "the vendor"))
        ),
    }


def _raiser_type(user: User) -> str:
    if role_key(user.role) == "service_manager":
        return "service_manager"
    return "service_team" if is_service_team(user) else "sales"


def _email_vendor_to_approve(background_tasks: BackgroundTasks, vendor: Vendor, order: Order | None, approval: VendorExpenseApproval) -> None:
    if not vendor.email:
        return
    ref = (order.order_no if order else None) or str(approval.order_id)
    subject = f"Approval needed: extra expense on order {ref}"
    html_body = (
        f"<p>Dear {vendor.name_of_firm},</p>"
        f"<p>INDcool team has raised an extra expense of <b>Rs. {float(approval.amount):,.2f}</b> against your order "
        f"<b>{ref}</b>.</p>"
        f"<p><b>Reason:</b> {approval.reason}</p>"
        f"<p>Please sign in to your vendor portal to approve or reject this. Nothing is debited from "
        f"your account until you approve it.</p>"
        f"<p>Regards,<br/>INDcool team</p>"
    )
    text_body = (
        f"INDcool team has raised an extra expense of Rs. {float(approval.amount):,.2f} against order {ref}. "
        f"Reason: {approval.reason}. Sign in to your vendor portal to approve or reject it."
    )
    background_tasks.add_task(send_email, vendor.email, subject, html_body, text_body)


class VendorExpenseRaiseIn(BaseModel):
    order_id: int
    amount: float = Field(gt=0)
    reason: str = Field(min_length=3)


@router.post("/vendor-expenses")
def raise_vendor_expense(
    body: VendorExpenseRaiseIn, background_tasks: BackgroundTasks,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """Sales or the Service Team raises an extra delivery/installation expense against an order, for
    the order's own vendor to approve on their own portal. Nothing debits until the vendor approves."""
    if not _can_coordinate_with_vendor(db, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot raise this")
    order = db.get(Order, body.order_id)
    if order is None or order.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    if order.vendor_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This order has no vendor")
    vendor = db.get(Vendor, order.vendor_id)
    if vendor is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Vendor not found")

    approval = VendorExpenseApproval(
        order_id=order.id, vendor_id=vendor.id, amount=body.amount, reason=body.reason,
        raised_by_user_id=user.id, raised_by_type=_raiser_type(user),
        status="Awaiting Approval",  # a Sub Admin or the Admin approves it before the vendor sees it
    )
    db.add(approval)
    db.commit()
    db.refresh(approval)
    return _vendor_expense_out(approval, order, vendor, user)


@router.get("/vendor-expenses")
def list_vendor_expenses(
    vendor_id: Optional[int] = None, order_id: Optional[int] = None,
    status_filter: Optional[str] = Query(None, alias="status"),
    mine: bool = False,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    if role_key(user.role) == "vendor":
        own_vendor = db.scalar(select(Vendor).where(Vendor.email == user.email))
        if own_vendor is None:
            return []
        vendor_id = own_vendor.id
    elif mine:
        pass  # "what I raised" needs no module permission beyond being able to raise one in the first place
    elif not (can_act_on(db, user, "vendor_ledger", "can_view", None) or can_act_on(db, user, "orders", "can_view", None)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot view this")

    stmt = select(VendorExpenseApproval).order_by(VendorExpenseApproval.created_at.desc())
    if mine:
        stmt = stmt.where(VendorExpenseApproval.raised_by_user_id == user.id)
    if vendor_id:
        stmt = stmt.where(VendorExpenseApproval.vendor_id == vendor_id)
    if order_id:
        stmt = stmt.where(VendorExpenseApproval.order_id == order_id)
    if role_key(user.role) == "vendor":
        # the vendor sees a request only after the Sub Admin / Admin has approved it
        stmt = stmt.where(VendorExpenseApproval.status != "Awaiting Approval", or_(VendorExpenseApproval.review_decision.is_(None), VendorExpenseApproval.review_decision != "Rejected"))
    if status_filter:
        stmt = stmt.where(VendorExpenseApproval.status == status_filter)
    rows = db.scalars(stmt.limit(200)).all()

    order_ids = {r.order_id for r in rows} or {0}
    vendor_ids = {r.vendor_id for r in rows} or {0}
    raiser_ids = {r.raised_by_user_id for r in rows if r.raised_by_user_id} or {0}
    orders = {o.id: o for o in db.scalars(select(Order).where(Order.id.in_(order_ids)))}
    vendors = {v.id: v for v in db.scalars(select(Vendor).where(Vendor.id.in_(vendor_ids)))}
    raisers = {u.id: u for u in db.scalars(select(User).where(User.id.in_(raiser_ids)))}
    return [
        _vendor_expense_out(r, orders.get(r.order_id), vendors.get(r.vendor_id), raisers.get(r.raised_by_user_id))
        for r in rows
    ]


class VendorExpenseReviewIn(BaseModel):
    decision: Literal["Approved", "Rejected"]
    note: Optional[str] = None


@router.post("/vendor-expenses/{approval_id}/review")
def review_vendor_expense(
    approval_id: int, body: VendorExpenseReviewIn, background_tasks: BackgroundTasks,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """A Sub Admin or the Admin approves (then it goes to the vendor) or rejects (it stops here) an extra
    delivery / other expense raised from the INDcool side."""
    if role_key(user.role) not in ("sub_admin", "admin"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only a Sub Admin or the Admin can approve this")
    approval = db.scalar(select(VendorExpenseApproval).where(VendorExpenseApproval.id == approval_id).with_for_update())
    if approval is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    if approval.status != "Awaiting Approval":
        raise HTTPException(status.HTTP_409_CONFLICT, "This has already been decided")
    note = (body.note or "").strip()
    if body.decision == "Rejected" and len(note) < 5:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Write the reason for rejecting (at least 5 letters)")
    approval.review_decision = body.decision
    approval.reviewed_by_user_id = user.id
    approval.reviewed_at = datetime.now(timezone.utc)
    approval.review_note = note or None
    order = db.get(Order, approval.order_id)
    vendor = db.get(Vendor, approval.vendor_id)
    raiser = db.get(User, approval.raised_by_user_id) if approval.raised_by_user_id else None
    if body.decision == "Approved":
        approval.status = "Pending"  # now with the vendor
        if vendor is not None:
            _email_vendor_to_approve(background_tasks, vendor, order, approval)
    else:
        approval.status = "Rejected"
        approval.decided_at = approval.reviewed_at
        approval.decision_note = note
        if raiser is not None and raiser.email:
            ref = (order.order_no if order else None) or str(approval.order_id)
            background_tasks.add_task(
                send_email, raiser.email, f"Extra expense not approved: order {ref}",
                f"<p>Your extra expense of Rs. {float(approval.amount):,.2f} on order {ref} was not approved by {user.name}.</p><p><b>Reason:</b> {note}</p><p>You can raise it again, as it was or with an amendment.</p>",
                f"Your extra expense of Rs. {float(approval.amount):,.2f} on order {ref} was not approved. Reason: {note}. You can raise it again.",
            )
    db.commit()
    return _vendor_expense_out(approval, order, vendor, raiser)


class VendorExpenseReraiseIn(BaseModel):
    amend: bool = False
    amount: Optional[float] = Field(default=None, gt=0)
    reason: Optional[str] = None


@router.post("/vendor-expenses/{approval_id}/reraise")
def reraise_vendor_expense(
    approval_id: int, body: VendorExpenseReraiseIn,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """The person who raised a rejected request raises it again, as it was or with an amendment. It is a new
    request that goes through the approvals from the start; the old one stays Rejected and points to it."""
    old = db.scalar(select(VendorExpenseApproval).where(VendorExpenseApproval.id == approval_id).with_for_update())
    if old is None or old.raised_by_user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    if old.status != "Rejected":
        raise HTTPException(status.HTTP_409_CONFLICT, "Only a rejected request can be raised again")
    if old.reraised_as_id is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This has already been raised again")
    amount, reason = float(old.amount), old.reason
    if body.amend:
        new_reason = (body.reason or "").strip()
        if body.amount is None or len(new_reason) < 5:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Enter the new amount and say what changed (at least 5 letters)")
        amount, reason = body.amount, new_reason
    new = VendorExpenseApproval(
        order_id=old.order_id, vendor_id=old.vendor_id, amount=amount, reason=reason, raised_by_user_id=user.id,
        raised_by_type=old.raised_by_type, status="Awaiting Approval", reraised_from_id=old.id, reraise_amended=body.amend,
    )
    db.add(new)
    db.flush()
    old.reraised_as_id = new.id
    db.commit()
    db.refresh(new)
    return _vendor_expense_out(new, db.get(Order, new.order_id), db.get(Vendor, new.vendor_id), user)


class VendorExpenseDecideIn(BaseModel):
    decision: Literal["Approved", "Rejected"]
    note: Optional[str] = None


@router.post("/vendor-expenses/{approval_id}/decide")
def decide_vendor_expense(
    approval_id: int, body: VendorExpenseDecideIn,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    # Locked so two concurrent decide calls on the same approval can't both pass the status=="Pending"
    # check below and both post a debit (security review, 2026-10-27).
    approval = db.scalar(select(VendorExpenseApproval).where(VendorExpenseApproval.id == approval_id).with_for_update())
    if approval is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    if role_key(user.role) != "vendor":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the vendor can decide this")
    vendor = db.scalar(select(Vendor).where(Vendor.email == user.email))
    if vendor is None or vendor.id != approval.vendor_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This approval is not for your vendor account")
    if approval.status != "Pending":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This has already been decided")

    approval.status = body.decision
    approval.decided_at = datetime.now(timezone.utc)
    approval.decision_note = body.note
    order = db.get(Order, approval.order_id)
    if body.decision == "Approved":
        ref = order.order_no if order else approval.order_id
        db.add(AccountLedgerEntry(
            party_type="vendor", party_id=approval.vendor_id, entry_type="debit", amount=approval.amount,
            description=f"Order {ref} -- approved extra expense. {approval.reason}",
            source_type="vendor_approved_expense", source_id=approval.id,
            entry_date=datetime.now(timezone.utc).date(), created_by_user_id=user.id,
        ))
    db.commit()
    raiser = db.get(User, approval.raised_by_user_id) if approval.raised_by_user_id else None
    return _vendor_expense_out(approval, order, vendor, raiser)


def _statement_import_out(imp: BankStatementImport, lines: list[BankStatementLine]) -> dict:
    return {
        "id": imp.id, "file_name": imp.file_name, "created_at": imp.created_at,
        "line_count": len(lines),
        "lines": [_statement_line_out(l) for l in lines],
    }


def _statement_line_out(line: BankStatementLine) -> dict:
    return {
        "id": line.id, "line_date": line.line_date, "description": line.description, "amount": float(line.amount),
        "matched_party_type": line.matched_party_type, "matched_party_id": line.matched_party_id,
        "match_confidence": float(line.match_confidence) if line.match_confidence is not None else None,
        "match_reason": line.match_reason, "status": line.status,
        "pending_payment_id": line.pending_payment_id,
    }


@router.post("/statements/upload")
async def upload_statement(
    file: UploadFile, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """Accounts uploads a bank statement CSV; each row is matched against vendors and engineers by
    phone/code/name and held for review -- nothing posts to a ledger until a line is confirmed."""
    if not (can_act_on(db, user, "vendor_ledger", "can_edit", None) or can_act_on(db, user, "engineer_ledger", "can_edit", None)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot upload statements")

    extension = validate_upload(
        file,
        allowed_ext={".csv"},
        allowed_mime={"text/csv", "application/vnd.ms-excel", "application/csv", "text/plain", "application/octet-stream"},
    )
    contents = await file.read()
    if len(contents) > 10 * 1024 * 1024:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "File exceeds 10MB limit")
    if not contents:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Empty file")
    try:
        parsed = parse_csv(contents)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if not parsed:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No payout rows found in this file")

    file_path = persist_upload(contents, extension, "bank_statements", reencode_images=False)
    imp = BankStatementImport(uploaded_by_user_id=user.id, file_name=file.filename or "statement.csv", file_path=file_path)
    db.add(imp)
    db.flush()

    lines: list[BankStatementLine] = []
    for p in parsed:
        party_type, party_id, confidence, reason = match_description(db, p.description)
        line = BankStatementLine(
            import_id=imp.id, line_date=p.line_date, description=p.description, amount=p.amount,
            matched_party_type=party_type, matched_party_id=party_id,
            match_confidence=confidence or None, match_reason=reason or None,
            status="matched" if party_type else "unmatched",
        )
        db.add(line)
        lines.append(line)
    db.commit()
    return _statement_import_out(imp, lines)


@router.get("/statements/{import_id}")
def get_statement(import_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not (can_act_on(db, user, "vendor_ledger", "can_edit", None) or can_act_on(db, user, "engineer_ledger", "can_edit", None)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot view this")
    imp = db.get(BankStatementImport, import_id)
    if imp is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    lines = list(db.scalars(select(BankStatementLine).where(BankStatementLine.import_id == import_id).order_by(BankStatementLine.id)))
    return _statement_import_out(imp, lines)


class ConfirmLineIn(BaseModel):
    party_type: PartyType
    party_id: int
    amount: Optional[float] = Field(default=None, gt=0)


@router.post("/statements/{import_id}/lines/{line_id}/confirm")
def confirm_statement_line(
    import_id: int, line_id: int, body: ConfirmLineIn,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    _require(db, user, body.party_type, "can_edit")
    # Locked for the same reason as process_return above: two concurrent confirms on the same line must
    # not both pass the status check and both post/queue a debit.
    line = db.scalar(
        select(BankStatementLine)
        .where(BankStatementLine.id == line_id, BankStatementLine.import_id == import_id)
        .with_for_update()
    )
    if line is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Statement line not found")
    if line.status in ("posted", "pending_audit"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This line has already been posted or submitted for audit")
    party = _load_party(db, body.party_type, body.party_id)
    amount = body.amount if body.amount is not None else float(line.amount)
    description = f"Bank statement: {line.description}"

    line.matched_party_type = body.party_type
    line.matched_party_id = body.party_id
    if is_system_admin(user):
        entry = AccountLedgerEntry(
            party_type=body.party_type, party_id=body.party_id, entry_type="debit", amount=amount,
            description=description, source_type="bank_statement", source_id=line.id,
            entry_date=line.line_date, created_by_user_id=user.id, audit_bypassed=True,
        )
        db.add(entry)
        db.flush()
        line.status = "posted"
        line.ledger_entry_id = entry.id
    else:
        pending = _create_pending_payment(
            db, party_type=body.party_type, party_id=body.party_id, amount=amount, description=description,
            source_type="bank_statement", source_id=line.id, entry_date=line.line_date, raised_by_user_id=user.id,
        )
        line.status = "pending_audit"
        line.pending_payment_id = pending.id
    db.commit()
    return _statement_line_out(line)


@router.post("/statements/{import_id}/lines/{line_id}/ignore")
def ignore_statement_line(import_id: int, line_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not (can_act_on(db, user, "vendor_ledger", "can_edit", None) or can_act_on(db, user, "engineer_ledger", "can_edit", None)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot do this")
    line = db.scalar(select(BankStatementLine).where(BankStatementLine.id == line_id, BankStatementLine.import_id == import_id))
    if line is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Statement line not found")
    if line.status in ("posted", "pending_audit"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This line has already been posted or submitted for audit")
    line.status = "ignored"
    db.commit()
    return _statement_line_out(line)


@router.get("/audit/pending")
def list_pending_payments(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Audit's queue: every debit Accounts/Accounts Manager generated (a manual entry, a return, a
    confirmed bank statement line) that hasn't posted yet. Admin bypasses this queue entirely -- its
    rows never show up here, they post straight away with audit_bypassed=True on the ledger entry."""
    if not can_act_on(db, user, "ledger_audit", "can_view", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot view this")
    rows = db.scalars(
        select(PendingLedgerPayment).where(PendingLedgerPayment.status == "Pending").order_by(PendingLedgerPayment.created_at)
    ).all()
    return [_pending_payment_out(db, p) for p in rows]


class AuditDecideIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=200)
    decision: Literal["Approved", "Rejected"]
    note: Optional[str] = None


@router.post("/audit/decide")
def decide_pending_payments(
    body: AuditDecideIn, db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    """Approve or reject one or several pending payments in one call -- the "batch" option: Audit
    multi-selects a day's worth of items and decides them together."""
    if not can_act_on(db, user, "ledger_audit", "can_edit", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot do this")
    if body.decision == "Rejected" and not (body.note or "").strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "A note is required when rejecting")

    # Locked: a double-click or a retried request on the same batch must not both pass the "still
    # Pending" check below -- confirmed exploitable before this lock, doubling the posted debit
    # (security review, 2026-10-27).
    rows = db.scalars(select(PendingLedgerPayment).where(PendingLedgerPayment.id.in_(body.ids)).with_for_update()).all()
    found = {r.id for r in rows}
    missing = set(body.ids) - found
    if missing:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Not found: {sorted(missing)}")
    not_pending = [r.id for r in rows if r.status != "Pending"]
    if not_pending:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Already decided: {sorted(not_pending)}")

    for p in rows:
        p.status = body.decision
        p.decided_by_user_id = user.id
        p.decided_at = datetime.now(timezone.utc)
        p.decision_note = body.note
        if body.decision == "Approved":
            _post_pending_payment(db, p)
        else:
            if p.source_type == "bank_statement" and p.source_id:
                line = db.get(BankStatementLine, p.source_id)
                if line is not None and line.pending_payment_id == p.id:
                    line.status = "matched"  # back to reviewable -- not ignored, Accounts can re-confirm
                    line.pending_payment_id = None
            if p.source_type == "return" and p.source_id:
                order = db.get(Order, p.source_id)
                # Only reopen the order if nothing from this return ever actually posted or is still
                # pending elsewhere -- a partially-approved return (one leg posted) stays "processed".
                still_active = db.scalar(
                    select(func.count()).select_from(PendingLedgerPayment).where(
                        PendingLedgerPayment.source_type == "return", PendingLedgerPayment.source_id == p.source_id,
                        PendingLedgerPayment.status == "Pending", PendingLedgerPayment.id != p.id,
                    )
                ) or 0
                already_posted = db.scalar(
                    select(func.count()).select_from(AccountLedgerEntry).where(
                        AccountLedgerEntry.source_type == "return", AccountLedgerEntry.source_id == p.source_id,
                    )
                ) or 0
                if order is not None and not still_active and not already_posted:
                    order.accounts_return_processed_at = None
    db.commit()
    return [_pending_payment_out(db, p) for p in rows]


@router.get("/vendors")
def list_vendors(
    state: Optional[str] = None, district: Optional[str] = None, phone: Optional[str] = None,
    code: Optional[str] = None, q: Optional[str] = None, raised_by: Optional[str] = None,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    _require(db, user, "vendor", "can_view")
    stmt = select(Vendor).where(Vendor.deleted_at.is_(None))
    if role_key(user.role) == "vendor":
        # A vendor_ledger can_view tick is meant to let a vendor see their OWN ledger, not browse
        # every other vendor's balance and GST number -- same reasoning as _enforce_self_scope
        # below, which this list endpoint had no equivalent of (security review).
        stmt = stmt.where(Vendor.email == user.email)
    if state:
        stmt = stmt.where(Vendor.state == state)
    if district:
        stmt = stmt.where(Vendor.district == district)
    if phone:
        stmt = stmt.where(Vendor.contact_mobile.ilike(f"%{phone.strip()}%"))
    if code:
        stmt = stmt.where(Vendor.vendor_code.ilike(f"%{code.strip()}%"))
    if q:
        stmt = stmt.where(Vendor.name_of_firm.ilike(f"%{q.strip()}%"))
    vendors = db.scalars(stmt.order_by(Vendor.name_of_firm).limit(100)).all()
    expenses = _vendor_expense_totals(db, [v.id for v in vendors], raised_by)
    out = []
    for v in vendors:
        entries = _entries(db, "vendor", v.id)
        balance = compute_balance(entries)
        overdue = compute_overdue_days(compute_oldest_unpaid_since(entries), v.payment_cycle_days)
        out.append({
            "id": v.id, "name": v.name_of_firm, "code": v.vendor_code, "phone": v.contact_mobile,
            "gst_no": v.gst_no, "balance": float(balance), "overdue_days": overdue,
            "expenses": expenses.get(v.id, _empty_expenses()),
        })
    return out


def _empty_expenses() -> dict:
    zero = {"raised": 0.0, "raised_count": 0, "approved": 0.0, "approved_count": 0, "awaiting": 0.0, "awaiting_count": 0,
            "rejected": 0.0, "rejected_count": 0, "reraised": 0.0, "reraised_count": 0}
    return {"vendor": dict(zero), "extra": dict(zero), "total_approved": 0.0}


def _vendor_expense_totals(db: Session, vendor_ids: list[int], raised_by: Optional[str]) -> dict:
    """Per vendor: expenses the vendor raised ("vendor") and extra delivery / other expenses raised by Sales or
    Service for the vendor to approve ("extra", optionally only those raised by one kind of person)."""
    from sqlalchemy import func

    from app.models.vendor_expense_request import VendorExpenseRequest

    out = {vid: _empty_expenses() for vid in vendor_ids}
    if not vendor_ids:
        return out
    by_status = {"Posted": "approved", "Approved": "approved", "Rejected": "rejected", "Pending": "awaiting", "Awaiting Approval": "awaiting"}

    def add(group: str, vid: int, status_: str, count: int, amount, reraised: bool = False) -> None:
        g = out[vid][group]
        g["raised"] += float(amount or 0)
        g["raised_count"] += count
        key = "reraised" if (reraised and status_ == "Rejected") else by_status.get(status_)
        if key:
            g[key] += float(amount or 0)
            g[key + "_count"] += count

    for vid, st, n, amt in db.execute(
        select(VendorExpenseRequest.vendor_id, VendorExpenseRequest.status, func.count(), func.sum(VendorExpenseRequest.amount))
        .where(VendorExpenseRequest.vendor_id.in_(vendor_ids)).group_by(VendorExpenseRequest.vendor_id, VendorExpenseRequest.status)
    ):
        add("vendor", vid, st, n, amt)
    q2 = select(VendorExpenseApproval.vendor_id, VendorExpenseApproval.status, VendorExpenseApproval.reraised_as_id.is_not(None), func.count(), func.sum(VendorExpenseApproval.amount)).where(
        VendorExpenseApproval.vendor_id.in_(vendor_ids))
    if raised_by in ("sales", "service_team", "service_manager"):
        q2 = q2.where(VendorExpenseApproval.raised_by_type == raised_by)
    for vid, st, rr, n, amt in db.execute(q2.group_by(VendorExpenseApproval.vendor_id, VendorExpenseApproval.status, VendorExpenseApproval.reraised_as_id.is_not(None))):
        add("extra", vid, st, n, amt, bool(rr))
    for e in out.values():
        e["total_approved"] = e["vendor"]["approved"] + e["extra"]["approved"]
    return out


@router.get("/engineers")
def list_engineers(
    state: Optional[str] = None, district: Optional[str] = None, phone: Optional[str] = None,
    q: Optional[str] = None,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    _require(db, user, "engineer", "can_view")
    stmt = select(User).where(User.deleted_at.is_(None))
    stmt = stmt.where(func.lower(func.trim(User.role)).in_(["engineer", "engineer non gst", "engineer_non_gst", "engineer non-gst", "engineer nongst"]))
    if role_key(user.role) == "engineer":
        stmt = stmt.where(User.id == user.id)  # self-scope, same reasoning as the vendor list above
    if state:
        stmt = stmt.where(User.state == state)
    if district:
        stmt = stmt.where(User.district == district)
    if phone:
        stmt = stmt.where(User.phone.ilike(f"%{phone.strip()}%"))
    if q:
        stmt = stmt.where(or_(User.name.ilike(f"%{q.strip()}%"), User.id == (int(q) if q.isdigit() else -1)))
    users = db.scalars(stmt.order_by(User.name).limit(100)).all()
    out = []
    for u in users:
        entries = _entries(db, "engineer", u.id)
        balance = compute_balance(entries)
        overdue = compute_overdue_days(compute_oldest_unpaid_since(entries), u.payment_cycle_days)
        out.append({
            "id": u.id, "name": u.name, "code": f"ENG-{u.id:04d}", "phone": u.phone,
            "role": u.role, "balance": float(balance), "overdue_days": overdue,
        })
    return out


@router.get("/couriers")
def list_couriers(q: Optional[str] = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require(db, user, "courier", "can_view")
    _block_vendor_and_engineer(user)
    stmt = select(Courier).where(Courier.deleted_at.is_(None))
    if q:
        stmt = stmt.where(Courier.courier_name.ilike(f"%{q.strip()}%"))
    couriers = db.scalars(stmt.order_by(Courier.courier_name).limit(100)).all()
    out = []
    for c in couriers:
        entries = _entries(db, "courier", c.id)
        balance = compute_balance(entries)
        overdue = compute_overdue_days(compute_oldest_unpaid_since(entries), c.payment_cycle_days)
        out.append({
            "id": c.id, "name": c.courier_name, "code": f"CR-{c.id:04d}", "phone": c.contact_mobile,
            "balance": float(balance), "overdue_days": overdue,
        })
    return out


@router.get("/{party_type}/{party_id}")
def get_ledger(party_type: PartyType, party_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _require(db, user, party_type, "can_view")
    _enforce_self_scope(db, user, party_type, party_id)
    party = _load_party(db, party_type, party_id)
    can_edit = can_act_on(db, user, MODULE_FOR[party_type], "can_edit", None)
    return _detail(db, party_type, party_id, party, can_edit)


class LedgerEntryDeleteIn(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


@router.post("/entries/{entry_id}/duplicate-ok")
def mark_duplicate_correct(entry_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Accounts, Audit, Sub Admin or Admin looked at a possible double entry and says it is correct.
    Every entry that matches it the same way is marked too, so the colour goes away for the whole set."""
    if role_key(user.role) not in ("admin", "sub_admin", "accounts", "audit"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot do this")
    entry = db.get(AccountLedgerEntry, entry_id)
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Entry not found")
    entries = _entries(db, entry.party_type, entry.party_id)
    if entry.id not in _duplicate_ids(entries):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This entry is not marked as a possible double entry")
    amount = Decimal(str(entry.amount)).quantize(Decimal("0.01"))
    now = datetime.now(timezone.utc)
    for e in entries:
        if e.source_type == "opening" or e.entry_type != entry.entry_type:
            continue
        if Decimal(str(e.amount)).quantize(Decimal("0.01")) != amount:
            continue
        if e.entry_date == entry.entry_date or _ref(e.description) == _ref(entry.description):
            e.duplicate_checked_at = now
            e.duplicate_checked_by_user_id = user.id
    db.commit()
    return {"ok": True}


@router.post("/entries/{entry_id}/delete")
def delete_ledger_entry(entry_id: int, body: LedgerEntryDeleteIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Admin only. Deletes one manual or bank-statement entry for good; there is no restore."""
    if role_key(user.role) != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin can delete a ledger entry")
    reason = body.reason.strip()
    if len(reason) < 10:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Write a reason of at least 10 characters")
    entry = db.scalar(select(AccountLedgerEntry).where(AccountLedgerEntry.id == entry_id).with_for_update())
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Entry not found")
    if entry.source_type in NOT_DELETABLE_SOURCES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This entry comes from an order or an approval. Take it away there, not here.")
    db.add(LedgerEntryDeletion(
        party_type=entry.party_type, party_id=entry.party_id, entry_type=entry.entry_type, amount=entry.amount,
        description=entry.description, source_type=entry.source_type, entry_date=entry.entry_date,
        reason=reason, deleted_by_user_id=user.id,
    ))
    # Let go of anything that pointed at this entry, so a bank-statement line can be matched again.
    for line in db.scalars(select(BankStatementLine).where(BankStatementLine.ledger_entry_id == entry.id)).all():
        line.ledger_entry_id = None
        line.pending_payment_id = None
        line.status = "unmatched"
    for pending in db.scalars(select(PendingLedgerPayment).where(PendingLedgerPayment.posted_entry_id == entry.id)).all():
        pending.posted_entry_id = None
    db.flush()
    db.delete(entry)
    db.commit()
    return {"ok": True}


def _can_set_opening_dates(user: User) -> bool:
    """Only Admin and Sub Admin may say which date an opening balance was taken on."""
    return role_key(user.role) in {"admin", "sub_admin"}


@router.get("/opening-balances")
def list_opening_balances(party_type: Optional[PartyType] = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not _can_set_opening_dates(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin or Sub Admin can open this page")
    stmt = select(AccountLedgerEntry).where(AccountLedgerEntry.source_type == "opening")
    if party_type:
        stmt = stmt.where(AccountLedgerEntry.party_type == party_type)
    rows = db.scalars(stmt.order_by(AccountLedgerEntry.party_type, AccountLedgerEntry.id)).all()
    items = [{
        "entry_id": e.id, "party_type": e.party_type, "party_id": e.party_id,
        "name": _party_name_safe(db, e.party_type, e.party_id) or f"#{e.party_id}",
        "amount": float(e.amount), "entry_type": e.entry_type, "entry_date": e.entry_date,
        "confirmed": e.date_confirmed_at is not None,
    } for e in rows]
    items.sort(key=lambda i: (i["confirmed"], i["party_type"], i["name"].lower()))
    return {"items": items, "not_confirmed": sum(1 for i in items if not i["confirmed"])}


class OpeningDateItem(BaseModel):
    party_type: PartyType
    party_id: int
    as_of: date


class OpeningDatesIn(BaseModel):
    items: list[OpeningDateItem] = Field(min_length=1, max_length=500)


@router.post("/opening-balances/dates")
def save_opening_dates(body: OpeningDatesIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not _can_set_opening_dates(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin or Sub Admin can change opening balance dates")
    today = datetime.now(timezone.utc).date()
    now = datetime.now(timezone.utc)
    entries = []
    for item in body.items:
        if item.as_of > today:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "An opening balance date cannot be in the future")
        entry = db.scalar(select(AccountLedgerEntry).where(
            AccountLedgerEntry.party_type == item.party_type, AccountLedgerEntry.party_id == item.party_id,
            AccountLedgerEntry.source_type == "opening").with_for_update())
        if entry is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No opening balance found for one of the parties")
        entries.append((entry, item.as_of))
    for entry, new_date in entries:
        if entry.entry_date != new_date:
            db.add(LedgerOpeningDateChange(entry_id=entry.id, old_date=entry.entry_date, new_date=new_date, changed_by_user_id=user.id))
            entry.entry_date = new_date
        entry.date_confirmed_at = now
    db.commit()
    return list_opening_balances(None, db, user)


class OpeningBalanceIn(BaseModel):
    amount: float = Field(ge=0)
    entry_type: Literal["credit", "debit"]
    as_of: Optional[date] = None


@router.post("/{party_type}/{party_id}/opening-balance")
def set_opening_balance(
    party_type: PartyType, party_id: int, body: OpeningBalanceIn,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    _require(db, user, party_type, "can_edit")
    _enforce_self_scope(db, user, party_type, party_id)
    party = _load_party(db, party_type, party_id)
    if body.as_of is not None and body.as_of > datetime.now(timezone.utc).date():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The opening balance date cannot be in the future")
    # Lock this party's own row for the rest of the call, same pattern as the order/approval locks
    # above -- without it, a double-click/retry could both miss the same not-yet-committed
    # "existing" row and insert two opening entries (security review).
    db.refresh(party, with_for_update=True)
    existing = db.scalar(
        select(AccountLedgerEntry).where(
            AccountLedgerEntry.party_type == party_type, AccountLedgerEntry.party_id == party_id,
            AccountLedgerEntry.source_type == "opening",
        )
        .with_for_update()
    )
    if body.as_of is not None and not _can_set_opening_dates(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin or Sub Admin can set the date of an opening balance")
    entry_date = body.as_of or (existing.entry_date if existing else datetime.now(timezone.utc).date())
    confirmed_now = datetime.now(timezone.utc) if body.as_of is not None else None
    if existing:
        if body.as_of is not None and existing.entry_date != body.as_of:
            db.add(LedgerOpeningDateChange(entry_id=existing.id, old_date=existing.entry_date, new_date=body.as_of, changed_by_user_id=user.id))
        existing.amount = body.amount
        existing.entry_type = body.entry_type
        existing.entry_date = entry_date
        existing.description = "Opening balance"
        if confirmed_now:
            existing.date_confirmed_at = confirmed_now
    else:
        entry = AccountLedgerEntry(
            party_type=party_type, party_id=party_id, entry_type=body.entry_type, amount=body.amount,
            description="Opening balance", source_type="opening", entry_date=entry_date,
            created_by_user_id=user.id, date_confirmed_at=confirmed_now,
        )
        db.add(entry)
        db.flush()
        if body.as_of is not None:
            db.add(LedgerOpeningDateChange(entry_id=entry.id, old_date=None, new_date=body.as_of, changed_by_user_id=user.id))
    db.commit()
    return _detail(db, party_type, party_id, party, True)


class CycleIn(BaseModel):
    payment_cycle_days: Optional[int] = Field(default=None, ge=1, le=365)


@router.post("/{party_type}/{party_id}/cycle")
def set_cycle(
    party_type: PartyType, party_id: int, body: CycleIn,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    _require(db, user, party_type, "can_edit")
    _enforce_self_scope(db, user, party_type, party_id)
    party = _load_party(db, party_type, party_id)
    party.payment_cycle_days = body.payment_cycle_days
    db.commit()
    return _detail(db, party_type, party_id, party, True)


class EntryIn(BaseModel):
    entry_type: Literal["credit", "debit"]
    amount: float = Field(gt=0)
    description: str = Field(min_length=2)
    entry_date: Optional[date] = None
    source_type: Literal["manual", "bank_statement", "return"] = "manual"
    source_id: Optional[int] = None
    confirm_duplicate: bool = False


@router.post("/{party_type}/{party_id}/entries")
def add_entry(
    party_type: PartyType, party_id: int, body: EntryIn,
    db: Session = Depends(get_db), user: User = Depends(get_current_user),
):
    _require(db, user, party_type, "can_edit")
    _enforce_self_scope(db, user, party_type, party_id)
    party = _load_party(db, party_type, party_id)
    entry_date = body.entry_date or datetime.now(timezone.utc).date()
    amount_key = Decimal(str(body.amount)).quantize(Decimal("0.01"))
    for e in _entries(db, party_type, party_id):
        if e.source_type == "opening" or e.entry_type != body.entry_type:
            continue
        if Decimal(str(e.amount)).quantize(Decimal("0.01")) != amount_key:
            continue
        if _ref(e.description) == _ref(body.description):
            raise HTTPException(status.HTTP_409_CONFLICT, detail={
                "code": "same_reference",
                "message": f"Not entered. \"{e.description}\" for the same amount is already in this ledger ({e.entry_date:%d %b %Y}). The same reference cannot be entered twice.",
            })
        if e.entry_date == entry_date and not body.confirm_duplicate:
            raise HTTPException(status.HTTP_409_CONFLICT, detail={
                "code": "same_day",
                "message": f"The same amount was already entered on this date (\"{e.description}\"). Check the reference first. If this is a different payment, enter it anyway; it will show in colour so others can check it.",
            })
    if body.entry_type == "debit" and not is_system_admin(user):
        _create_pending_payment(
            db, party_type=party_type, party_id=party_id, amount=body.amount, description=body.description,
            source_type=body.source_type, source_id=body.source_id, entry_date=entry_date, raised_by_user_id=user.id,
        )
    else:
        db.add(AccountLedgerEntry(
            party_type=party_type, party_id=party_id, entry_type=body.entry_type, amount=body.amount,
            description=body.description, source_type=body.source_type, source_id=body.source_id,
            entry_date=entry_date, created_by_user_id=user.id,
            audit_bypassed=body.entry_type == "debit",
        ))
    db.commit()
    return _detail(db, party_type, party_id, party, True)



@router.get("/dashboard")
def dashboard(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    _block_vendor_and_engineer(user)
    if not (can_act_on(db, user, "vendor_ledger", "can_edit", None) or can_act_on(db, user, "engineer_ledger", "can_edit", None)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot view the ledger dashboard")

    today = datetime.now(timezone.utc).date()
    month_start = today.replace(day=1)

    all_entries = list(db.scalars(select(AccountLedgerEntry)).all())
    by_party: dict[tuple[str, int], list[AccountLedgerEntry]] = {}
    for e in all_entries:
        by_party.setdefault((e.party_type, e.party_id), []).append(e)

    total_due = Decimal("0")
    paid_this_month = Decimal("0")
    overdue_amount = Decimal("0")
    overdue_rows = []
    for e in all_entries:
        if e.entry_type == "debit" and e.entry_date >= month_start:
            paid_this_month += Decimal(str(e.amount))

    vendors = {v.id: v for v in db.scalars(select(Vendor).where(Vendor.deleted_at.is_(None))).all()}
    engineers = {u.id: u for u in db.scalars(select(User).where(User.deleted_at.is_(None))).all()}

    for (party_type, party_id), entries in by_party.items():
        party = vendors.get(party_id) if party_type == "vendor" else engineers.get(party_id)
        if party is None:
            continue
        balance = compute_balance(entries)
        total_due += balance
        oldest = compute_oldest_unpaid_since(entries)
        overdue_days = compute_overdue_days(oldest, party.payment_cycle_days)
        if overdue_days > 0 and balance > 0:
            overdue_amount += balance
            overdue_rows.append({
                "party_type": party_type, "party_id": party_id, "name": _party_name(party, party_type),
                "cycle_days": party.payment_cycle_days, "oldest_unpaid_since": oldest,
                "overdue_days": overdue_days, "balance": float(balance),
            })
    overdue_rows.sort(key=lambda r: -r["overdue_days"])

    month_wise = []
    for i in range(5, -1, -1):
        m_start = (month_start.replace(day=1) - timedelta(days=30 * i)).replace(day=1)
        m_end_month = m_start.month % 12 + 1
        m_end_year = m_start.year + (1 if m_start.month == 12 else 0)
        m_end = m_start.replace(year=m_end_year, month=m_end_month)
        due = sum((Decimal(str(e.amount)) for e in all_entries if e.entry_type == "credit" and m_start <= e.entry_date < m_end), Decimal("0"))
        paid = sum((Decimal(str(e.amount)) for e in all_entries if e.entry_type == "debit" and m_start <= e.entry_date < m_end), Decimal("0"))
        month_wise.append({"month": m_start.strftime("%Y-%m"), "due": float(due), "paid": float(paid)})

    return {
        "total_due": float(total_due),
        "paid_this_month": float(paid_this_month),
        "overdue_amount": float(overdue_amount),
        "overdue_count": len(overdue_rows),
        "overdue": overdue_rows,
        "month_wise": month_wise,
    }
