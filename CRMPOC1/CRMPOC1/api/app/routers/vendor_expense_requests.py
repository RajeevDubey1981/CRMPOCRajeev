"""Vendor expense requests: the vendor raises an extra expense on one of their own orders; Sub Admin, Accounts, Audit
and Admin approve it in that order; only the Admin's approval posts it to the vendor's ledger (Dena hai / Cr)."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.account_ledger import AccountLedgerEntry
from app.models.order import Order
from app.models.user import User
from app.models.vendor import Vendor
from app.models.vendor_expense_request import KINDS, STAGE_LABELS, STAGE_ROLES, VendorExpenseRequest, VendorExpenseStep
from app.routers.orders import _vendor_ids_for_user
from app.services.email_service import send_email
from app.services.file_service import save_upload
from app.services.role_access import role_key

router = APIRouter(prefix="/api/vendor-expense-requests", tags=["vendor-expense-requests"])

REVIEW_ROLES = {"sub_admin", "accounts", "admin"}  # Audit no longer approves these; its stage is skipped


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _out(db: Session, r: VendorExpenseRequest, detail: bool = False) -> dict:
    order = db.get(Order, r.order_id)
    vendor = db.get(Vendor, r.vendor_id)
    where = "Posted to ledger" if r.status == "Posted" else "Rejected" if r.status == "Rejected" else f"With {STAGE_LABELS[r.stage]}"
    out = {
        "id": r.id, "ref": f"EXP-{r.id:04d}", "order_id": r.order_id, "order_no": order.order_no if order else None,
        "vendor_id": r.vendor_id, "vendor_name": vendor.name_of_firm if vendor else None, "kind": r.kind,
        "amount": float(r.amount), "reason": r.reason, "proof_path": r.proof_path, "stage": r.stage,
        "stage_label": STAGE_LABELS[r.stage] if r.stage < 4 else None, "status": r.status, "where": where,
        "created_at": r.created_at, "closed_at": r.closed_at,
    }
    if detail:
        steps = db.scalars(select(VendorExpenseStep).where(VendorExpenseStep.request_id == r.id).order_by(VendorExpenseStep.id)).all()
        names = {u.id: u.name for u in db.scalars(select(User).where(User.id.in_({s.user_id for s in steps if s.user_id} or {0})))}
        out["steps"] = [{"action": s.action, "stage": s.stage, "stage_label": STAGE_LABELS[s.stage] if s.stage is not None and s.stage < 4 else None,
                         "by": names.get(s.user_id) or "System", "note": s.note, "at": s.created_at} for s in steps]
    return out


def _step(db: Session, r: VendorExpenseRequest, action: str, user: User | None, note: str | None = None, stage: int | None = None) -> None:
    db.add(VendorExpenseStep(request_id=r.id, stage=r.stage if stage is None else stage, action=action, user_id=user.id if user else None, note=note))


@router.post("")
async def raise_request(
    background_tasks: BackgroundTasks,
    order_id: int = Form(...),
    kind: str = Form(...),
    amount: float = Form(...),
    reason: str = Form(...),
    proof: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if role_key(user.role) != "vendor":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only a vendor can raise an expense approval")
    vendor_ids = _vendor_ids_for_user(db, user)
    order = db.get(Order, order_id)
    if order is None or order.deleted_at is not None or order.vendor_id not in vendor_ids:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    if kind not in KINDS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Choose the kind of expense")
    if amount <= 0 or amount > 10_000_000:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Enter a valid amount")
    reason = reason.strip()
    if len(reason) < 5:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Say what the money was spent on (at least 5 letters)")
    if not proof or not proof.filename:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Attach the bill or proof")
    path = await save_upload(proof, module="vendor_expenses")
    r = VendorExpenseRequest(order_id=order.id, vendor_id=order.vendor_id, kind=kind, amount=round(amount, 2), reason=reason,
                             proof_path=path, raised_by_user_id=user.id, stage=0, status="Pending")
    db.add(r)
    db.flush()
    _step(db, r, "raised", user, f"{kind}: ₹{amount:,.2f}. {reason}", stage=0)
    db.commit()
    db.refresh(r)
    return _out(db, r, detail=True)


def _visible(db: Session, user: User, mine_stage_only: bool):
    stmt = select(VendorExpenseRequest)
    key = role_key(user.role)
    if key == "vendor":
        ids = _vendor_ids_for_user(db, user)
        return stmt.where(VendorExpenseRequest.vendor_id.in_(ids or [-1]))
    if key not in REVIEW_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot see vendor expense requests")
    if mine_stage_only:
        return stmt.where(VendorExpenseRequest.status == "Pending", VendorExpenseRequest.stage == STAGE_ROLES.index(key))
    return stmt


@router.get("")
def list_requests(queue: bool = False, status_filter: str | None = Query(None, alias="status"), db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    stmt = _visible(db, user, queue)
    if status_filter:
        stmt = stmt.where(VendorExpenseRequest.status == status_filter)
    rows = db.scalars(stmt.order_by(desc(VendorExpenseRequest.id)).limit(300)).all()
    counts = {}
    if role_key(user.role) in REVIEW_ROLES:
        for r in db.scalars(select(VendorExpenseRequest).where(VendorExpenseRequest.status == "Pending")):
            counts[r.stage] = counts.get(r.stage, 0) + 1
    return {"items": [_out(db, r) for r in rows], "waiting_for_me": counts.get(STAGE_ROLES.index(role_key(user.role)), 0) if role_key(user.role) in REVIEW_ROLES else 0}


def _load(db: Session, user: User, request_id: int, lock: bool = False) -> VendorExpenseRequest:
    stmt = select(VendorExpenseRequest).where(VendorExpenseRequest.id == request_id)
    if lock:
        stmt = stmt.with_for_update()
    r = db.scalar(stmt)
    if r is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Request not found")
    key = role_key(user.role)
    if key == "vendor":
        if r.vendor_id not in _vendor_ids_for_user(db, user):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Request not found")
    elif key not in REVIEW_ROLES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Request not found")
    return r


@router.get("/{request_id}")
def get_request(request_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return _out(db, _load(db, user, request_id), detail=True)


class DecisionIn(BaseModel):
    note: str | None = None


def _my_turn(r: VendorExpenseRequest, user: User) -> None:
    key = role_key(user.role)
    if key not in REVIEW_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot approve vendor expenses")
    if r.status != "Pending":
        raise HTTPException(status.HTTP_409_CONFLICT, f"This request is already {r.status.lower()}")
    if STAGE_ROLES[r.stage] != key:
        raise HTTPException(status.HTTP_409_CONFLICT, f"This request is waiting for {STAGE_LABELS[r.stage]}, not for {STAGE_LABELS[STAGE_ROLES.index(key)]}")


def _tell_vendor(background_tasks: BackgroundTasks, db: Session, r: VendorExpenseRequest, subject: str, body: str) -> None:
    vendor = db.get(Vendor, r.vendor_id)
    if vendor and vendor.email:
        background_tasks.add_task(send_email, vendor.email, subject, f"<p>Dear {vendor.name_of_firm},</p><p>{body}</p><p>Regards,<br/>INDcool team</p>", body)


@router.post("/{request_id}/approve")
def approve(request_id: int, body: DecisionIn, background_tasks: BackgroundTasks, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    r = _load(db, user, request_id, lock=True)
    _my_turn(r, user)
    note = (body.note or "").strip() or None
    _step(db, r, "approved", user, note)
    r.stage += 1
    if r.stage == STAGE_ROLES.index("audit"):
        r.stage += 1  # Sub Admin, Accounts, then Admin
    if r.stage >= len(STAGE_ROLES):
        order = db.get(Order, r.order_id)
        ref = (order.order_no if order else None) or str(r.order_id)
        entry = AccountLedgerEntry(
            party_type="vendor", party_id=r.vendor_id, entry_type="credit", amount=r.amount,
            description=f"Approved extra expense ({r.kind}) — Order {ref}. {r.reason}",
            source_type="vendor_expense_request", source_id=r.id, entry_date=_now().date(), created_by_user_id=user.id,
        )
        db.add(entry)
        db.flush()
        r.ledger_entry_id = entry.id
        r.status = "Posted"
        r.closed_at = _now()
        _step(db, r, "posted", user, "Posted to the vendor ledger as Dena hai (Cr)", stage=3)
        _tell_vendor(background_tasks, db, r, f"Expense approved: order {ref}",
                     f"Your extra expense of Rs. {float(r.amount):,.2f} on order {ref} was approved by all four approvers and has been posted to your ledger.")
    db.commit()
    db.refresh(r)
    return _out(db, r, detail=True)


@router.post("/{request_id}/reject")
def reject(request_id: int, body: DecisionIn, background_tasks: BackgroundTasks, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    r = _load(db, user, request_id, lock=True)
    _my_turn(r, user)
    note = (body.note or "").strip()
    if len(note) < 5:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Write the reason for rejecting (at least 5 letters)")
    _step(db, r, "rejected", user, note)
    r.status = "Rejected"
    r.closed_at = _now()
    order = db.get(Order, r.order_id)
    ref = (order.order_no if order else None) or str(r.order_id)
    _tell_vendor(background_tasks, db, r, f"Expense not approved: order {ref}",
                 f"Your extra expense of Rs. {float(r.amount):,.2f} on order {ref} was not approved by {STAGE_LABELS[r.stage]}. Reason: {note}. You can raise a corrected request.")
    db.commit()
    db.refresh(r)
    return _out(db, r, detail=True)
