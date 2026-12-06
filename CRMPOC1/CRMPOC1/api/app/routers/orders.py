import csv
import io
import re
from datetime import date, datetime, timezone
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy import case, desc, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.database import get_db
from app.services.csd_tier import valid_csd_tier


def _apply_csd_tier_filter(stmt, market: str | None, csd_tier: str | None):
    """Every GeM order carries its own customer details regardless of its stored buyer tier, so
    filtering GeM + "GeM Customer" shows the full GeM set (a view of those details), not a
    partition -- only "GeM Vendor" and "Unset" actually narrow the GeM list by the stored tier."""
    if not csd_tier:
        return stmt
    if market == "gem" and csd_tier == "customer":
        return stmt
    return stmt.where(Order.csd_tier == (None if csd_tier == "unset" else csd_tier))
from app.services.vendor_market import vendor_profile_markets
from app.deps import get_current_user
from app.services.date_range import registered_between
from app.models.claim import Claim
from app.models.complaint import Complaint
from app.models.courier import Courier
from app.models.item_master import ItemMaster
from app.models.installation import InstallationRequest
from app.models.order import Order, OrderConsigneeAddress, OrderItem
from app.models.serial_history import SerialHistoryEvent
from app.models.vendor import Vendor
from app.models.user import User
from app.schemas.order import (
    ORDER_STATUSES,
    OrderAutocompleteSuggestion,
    OrderConsigneeAddressCreate,
    OrderConsigneeAddressOut,
    OrderConsigneeAddressesUpdate,
    OrderCreate,
    OrderItemCreate,
    OrderItemQuantitySummary,
    OrderItemOut,
    OrderItemConsigneeUpdate,
    OrderInstallationRequirementUpdate,
    OrderItemUpdate,
    OrderListItem,
    OrderListResponse,
    OrderOut,
    OrderUpdate,
    OrderVendorLineItemsReplace,
)
from app.services.file_service import save_upload
from app.services.phone_search import mobile_matches
from app.services.order_rules import contact_error, order_rule_errors, vendor_transition_error
from app.services.permissions import can_act_on
from app.services.order_installation_policy import require_order_installation, sync_order_installation_policy
from app.services.role_access import is_operations_admin, is_system_admin, is_sub_admin
from app.services.serial_history import EVENT_TYPES, create_serial_history_event
from app.services.workflow_notifications import (
    notify_customer_order_delivered,
    notify_vendor_new_order,
    notify_vendor_order_update,
)

router = APIRouter(prefix="/api/orders", tags=["orders"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _resolve_vendor_name(db: Session, vendor_id: int | None) -> str | None:
    if vendor_id is None:
        return None
    v = db.get(Vendor, vendor_id)
    return v.name_of_firm if v else None


def _resolve_vendor(db: Session, vendor_id: int | None) -> Vendor | None:
    return db.get(Vendor, vendor_id) if vendor_id is not None else None


def _resolve_user_name(db: Session, user_id: int | None) -> str | None:
    if user_id is None:
        return None
    u = db.get(User, user_id)
    return u.name if u else None


def _vendor_advance(db: Session, vendor_id: int, order_id: int | None):
    """The vendor's Dena hai balance (opening balance included), not counting this order's own OEM bill."""
    from app.models.account_ledger import AccountLedgerEntry
    from app.services.account_ledger import compute_balance

    stmt = select(AccountLedgerEntry).where(AccountLedgerEntry.party_type == "vendor", AccountLedgerEntry.party_id == vendor_id)
    if order_id is not None:
        stmt = stmt.where(~((AccountLedgerEntry.source_type == "oem_bill") & (AccountLedgerEntry.source_id == order_id)))
    return compute_balance(list(db.scalars(stmt).all()))


@router.get("/oem-advance")
def oem_advance(vendor_id: int, order_id: int | None = None, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """For the Bill Amount box: how much OEM bill this vendor's advance can cover right now."""
    if user.role == "vendor":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not available")
    order = db.get(Order, order_id) if order_id else None
    existing = float(order.oem_bill_amount) if order is not None and order.vendor_id == vendor_id and order.oem_bill_amount is not None else 0.0
    return {"advance": float(_vendor_advance(db, vendor_id, order_id)), "existing_bill": existing}


def _require_advance_for_oem_bill(db: Session, order: Order, data: dict) -> None:
    """From 6 Dec 2026: an OEM Bill Amount can be saved only if the vendor's advance (the Dena hai balance,
    opening balance included, not counting this order's own bill) is equal to or more than the amount.
    Only checked when the amount is being set or raised, so re-saving an old order with its bill unchanged,
    lowering a bill or removing it is never blocked."""
    from decimal import Decimal

    from app.models.account_ledger import AccountLedgerEntry
    from app.services.account_ledger import compute_balance

    if "oem_bill_amount" not in data or data["oem_bill_amount"] is None:
        return
    new = Decimal(str(data["oem_bill_amount"]))
    old = Decimal(str(order.oem_bill_amount)) if order.oem_bill_amount is not None else Decimal("0")
    vendor_id = data.get("vendor_id", order.vendor_id)
    if new <= 0 or vendor_id is None or (new <= old and vendor_id == order.vendor_id):
        return
    advance = _vendor_advance(db, vendor_id, order.id)
    if advance >= new:
        return
    vendor = db.get(Vendor, vendor_id)
    raise HTTPException(
        status.HTTP_400_BAD_REQUEST,
        f"Cannot save yet: {vendor.name_of_firm if vendor else 'the vendor'} has an advance of Rs. {advance:,.2f} but the OEM bill is "
        f"Rs. {new:,.2f}. Short by Rs. {new - advance:,.2f}. Ask Accounts to add the advance (Credit) to the vendor ledger first.",
    )


def _sync_oem_bill_ledger_entry(db: Session, order: Order) -> None:
    """Keeps the vendor's ledger (AccountLedgerEntry) in step with the order's OEM Bill Amount: one
    Debit entry (Lena hai: the vendor owes INDcool the bill) per order, created the first time an amount is set, updated in place (never
    duplicated) if it's edited again, and removed if the amount or the vendor is cleared."""
    from app.models.account_ledger import AccountLedgerEntry

    existing = db.scalar(
        select(AccountLedgerEntry).where(
            AccountLedgerEntry.party_type == "vendor",
            AccountLedgerEntry.source_type == "oem_bill",
            AccountLedgerEntry.source_id == order.id,
        )
    )
    if order.vendor_id is None or order.oem_bill_amount is None:
        if existing:
            db.delete(existing)
        return
    description = f"OEM Bill {order.oem_bill_no or '—'} — Order {order.order_no or order.id}"
    if existing:
        existing.party_id = order.vendor_id
        existing.entry_type = "debit"  # the OEM bill is a Debit (Lena hai) on the vendor
        existing.amount = order.oem_bill_amount
        existing.description = description
    else:
        db.add(AccountLedgerEntry(
            party_type="vendor", party_id=order.vendor_id, entry_type="debit", amount=order.oem_bill_amount,
            description=description, source_type="oem_bill", source_id=order.id,
            entry_date=order.order_date, created_by_user_id=order.created_by,
        ))


def _sync_freight_ledger_entry(db: Session, order: Order) -> None:
    """Keeps the courier's ledger (AccountLedgerEntry) in step with the order's Freight Amount: same
    one-entry-per-order pattern as _sync_oem_bill_ledger_entry above, but for the courier/transporter."""
    from app.models.account_ledger import AccountLedgerEntry

    existing = db.scalar(
        select(AccountLedgerEntry).where(
            AccountLedgerEntry.party_type == "courier",
            AccountLedgerEntry.source_type == "freight",
            AccountLedgerEntry.source_id == order.id,
        )
    )
    if order.courier_id is None or order.freight_amount is None:
        if existing:
            db.delete(existing)
        return
    description = f"Freight — Order {order.order_no or order.id}"
    if existing:
        existing.party_id = order.courier_id
        existing.amount = order.freight_amount
        existing.description = description
    else:
        db.add(AccountLedgerEntry(
            party_type="courier", party_id=order.courier_id, entry_type="credit", amount=order.freight_amount,
            description=description, source_type="freight", source_id=order.id,
            entry_date=order.order_date, created_by_user_id=order.created_by,
        ))


def _sync_return_freight_ledger_entry(db: Session, order: Order) -> None:
    """Keeps the courier's ledger in step with the order's Return Freight Amount -- the RTO leg's own
    waybill and cost, as its own entry (source_type="return_freight"), never merged into the outbound
    freight entry from _sync_freight_ledger_entry above."""
    from app.models.account_ledger import AccountLedgerEntry

    existing = db.scalar(
        select(AccountLedgerEntry).where(
            AccountLedgerEntry.party_type == "courier",
            AccountLedgerEntry.source_type == "return_freight",
            AccountLedgerEntry.source_id == order.id,
        )
    )
    if order.courier_id is None or order.return_freight_amount is None:
        if existing:
            db.delete(existing)
        return
    description = f"Return freight (LR {order.return_lrn_no or '—'}) — Order {order.order_no or order.id}"
    if existing:
        existing.party_id = order.courier_id
        existing.amount = order.return_freight_amount
        existing.description = description
    else:
        db.add(AccountLedgerEntry(
            party_type="courier", party_id=order.courier_id, entry_type="credit", amount=order.return_freight_amount,
            description=description, source_type="return_freight", source_id=order.id,
            entry_date=order.order_date, created_by_user_id=order.created_by,
        ))


def _vendors_for_user(db: Session, user: User) -> list[Vendor]:
    if user.role != "vendor":
        return []
    return db.scalars(
        select(Vendor).where(
            func.lower(func.trim(Vendor.email)) == (user.email or "").strip().lower(),
            Vendor.deleted_at.is_(None),
            Vendor.is_active == True,
        )
    ).all()


def _vendor_ids_for_user(db: Session, user: User) -> list[int]:
    return [vendor.id for vendor in _vendors_for_user(db, user)]


def _apply_order_visibility(stmt, user: User, vendor_ids: list[int]):
    if user.role == "vendor":
        if not vendor_ids:
            return stmt.where(Order.id == -1)
        return stmt.where(Order.vendor_id.in_(vendor_ids))
    return stmt


def _trimmed_query(value: str | None) -> str:
    return (value or "").strip()


def _apply_order_search_filter(stmt, search: str | None):
    query = _trimmed_query(search)
    if not query:
        return stmt
    like = f"%{query}%"
    return stmt.where(
        or_(
            Order.customer_contact.ilike(like),
            Order.order_no.ilike(like),
            Order.oem_bill_no.ilike(like),
            Order.customer_name.ilike(like),
            Order.customer_email.ilike(like),
            Vendor.vendor_code.ilike(like),
            Vendor.name_of_firm.ilike(like),
        )
    )


def _apply_order_box_filters(stmt, order_id: int | None, order_no: str | None, mobile: str | None, email: str | None):
    """The separate boxes of the order list: ID, order no, mobile (as typed, with +91 or spaces) and email."""
    if order_id is not None:
        stmt = stmt.where(Order.id == order_id)
    if order_no and order_no.strip():
        stmt = stmt.where(Order.order_no.ilike(f"%{order_no.strip()}%"))
    if mobile and mobile.strip():
        cond = mobile_matches(Order.customer_contact, mobile)
        stmt = stmt.where(cond if cond is not None else Order.customer_contact.ilike(f"%{mobile.strip()}%"))
    if email and email.strip():
        stmt = stmt.where(Order.customer_email.ilike(f"%{email.strip()}%"))
    return stmt


def _autocomplete_rank_expressions(query: str):
    q = query.lower()
    prefix = f"{q}%"
    contains = f"%{q}%"
    return [
        (
            "order_no",
            case(
                (func.lower(func.coalesce(Order.order_no, "")) == q, 0),
                (func.lower(func.coalesce(Order.order_no, "")).like(prefix), 1),
                (func.lower(func.coalesce(Order.order_no, "")).like(contains), 2),
                else_=100,
            ),
        ),
        (
            "oem_bill_no",
            case(
                (func.lower(func.coalesce(Order.oem_bill_no, "")) == q, 3),
                (func.lower(func.coalesce(Order.oem_bill_no, "")).like(prefix), 4),
                (func.lower(func.coalesce(Order.oem_bill_no, "")).like(contains), 5),
                else_=100,
            ),
        ),
        (
            "customer_contact",
            case(
                (func.lower(func.coalesce(Order.customer_contact, "")) == q, 6),
                (func.lower(func.coalesce(Order.customer_contact, "")).like(prefix), 7),
                (func.lower(func.coalesce(Order.customer_contact, "")).like(contains), 8),
                else_=100,
            ),
        ),
        (
            "vendor_code",
            case(
                (func.lower(func.coalesce(Vendor.vendor_code, "")) == q, 9),
                (func.lower(func.coalesce(Vendor.vendor_code, "")).like(prefix), 10),
                (func.lower(func.coalesce(Vendor.vendor_code, "")).like(contains), 11),
                else_=100,
            ),
        ),
        (
            "customer_name",
            case(
                (func.lower(func.coalesce(Order.customer_name, "")) == q, 12),
                (func.lower(func.coalesce(Order.customer_name, "")).like(prefix), 13),
                (func.lower(func.coalesce(Order.customer_name, "")).like(contains), 14),
                else_=100,
            ),
        ),
        (
            "vendor_name",
            case(
                (func.lower(func.coalesce(Vendor.name_of_firm, "")) == q, 15),
                (func.lower(func.coalesce(Vendor.name_of_firm, "")).like(prefix), 16),
                (func.lower(func.coalesce(Vendor.name_of_firm, "")).like(contains), 17),
                else_=100,
            ),
        ),
    ]


def _display_order_suggestion(row) -> str:
    bits = []
    if row.order_no:
        bits.append(f"Order: {row.order_no}")
    if row.oem_bill_no:
        bits.append(f"OEM: {row.oem_bill_no}")
    vendor_bits = " / ".join([part for part in [row.vendor_name, row.vendor_code] if part])
    if vendor_bits:
        bits.append(f"Vendor: {vendor_bits}")
    if row.customer_name:
        bits.append(f"Customer: {row.customer_name}")
    if row.customer_contact:
        bits.append(f"Mobile: {row.customer_contact}")
    return " | ".join(bits) if bits else f"Order #{row.order_id}"


def _resolve_courier_name(db: Session, courier_id: int | None) -> str | None:
    if courier_id is None:
        return None
    c = db.get(Courier, courier_id)
    return c.courier_name if c and c.deleted_at is None else None


def _ensure_active_courier(db: Session, courier_id: int | None) -> int | None:
    if courier_id is None:
        return None
    courier = db.get(Courier, courier_id)
    if courier is None or courier.deleted_at is not None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Selected courier is not active.")
    return courier_id


def _resolve_item_name(db: Session, item_id: int | None) -> str | None:
    if item_id is None:
        return None
    i = db.get(ItemMaster, item_id)
    return i.item_name if i else None


def _resolve_item_code(db: Session, item_id: int | None, fallback: str | None = None) -> str | None:
    if item_id is not None:
        item = db.get(ItemMaster, item_id)
        if item and item.item_code:
            return item.item_code
    return fallback or None


def _resolve_serial_count(db: Session, item_id: int | None, item_code: str | None = None) -> int:
    if item_id is not None:
        item_master = db.get(ItemMaster, item_id)
        if item_master is not None and item_master.deleted_at is None:
            return item_master.serial_count
    normalized_code = (item_code or "").strip()
    if normalized_code:
        item_master = db.scalar(
            select(ItemMaster).where(
                ItemMaster.item_code == normalized_code,
                ItemMaster.deleted_at.is_(None),
            )
        )
        if item_master is not None:
            return item_master.serial_count
    return 1


def _validate_serial_fields_for_item(
    serial_count: int,
    serial_1: str | None,
    serial_2: str | None,
    *,
    row_label: str,
    require_serials: bool = True,
) -> None:
    if not require_serials:
        return
    trimmed_1 = (serial_1 or "").strip()
    trimmed_2 = (serial_2 or "").strip()
    if serial_count >= 1 and not trimmed_1:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"{row_label}: Serial Number 1 is required for this item code",
        )
    if serial_count >= 2 and not trimmed_2:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"{row_label}: Serial Number 2 is required for this item code (2 serials per unit)",
        )


def _consignee_locked_item_ids(db: Session, order_id: int) -> set[int]:
    items = db.execute(select(OrderItem.id, OrderItem.serial_no, OrderItem.serial_no_2).where(OrderItem.order_id == order_id)).all()
    item_ids = {item.id for item in items}
    assignments = db.execute(select(
        InstallationRequest.order_item_id, InstallationRequest.serial_no, InstallationRequest.serial_no_2,
    ).where(
        InstallationRequest.assigned_engineer.is_not(None),
        InstallationRequest.status.notin_(("Returned - Location Not Verified", "Return Location Verified", "Return Approved - Closed")),
        or_(InstallationRequest.order_id == order_id, InstallationRequest.order_item_id.in_(item_ids)),
    )).all()
    locked = {row.order_item_id for row in assignments if row.order_item_id in item_ids}
    # Older requests may refer to the order and serials without a line-item ID.
    legacy_serials = {
        _normalize_serial(serial)
        for row in assignments if row.order_item_id is None
        for serial in (row.serial_no, row.serial_no_2) if _normalize_serial(serial)
    }
    for item in items:
        if any(_normalize_serial(serial) in legacy_serials for serial in (item.serial_no, item.serial_no_2) if serial):
            locked.add(item.id)
    return locked


def _hydrate_items(db: Session, order: Order) -> list[OrderItemOut]:
    consignees = {row.id: row for row in _load_consignee_addresses(db, order.id)}
    consignee_locked_ids = _consignee_locked_item_ids(db, order.id)
    rows = db.scalars(
        select(OrderItem)
        .where(OrderItem.order_id == order.id)
        .order_by(
            func.coalesce(OrderItem.item_code, ""),
            func.coalesce(OrderItem.id, 0),
        )
    ).all()
    from app.models.installation import InstallationStatusLog
    returned = {}
    for inst in db.scalars(select(InstallationRequest).where(InstallationRequest.order_item_id.in_([r.id for r in rows]), InstallationRequest.status == "Return Approved - Closed").order_by(InstallationRequest.id.desc())).all():
        returned.setdefault(inst.order_item_id, inst.id)
    reasons = {}
    for entry in db.scalars(select(InstallationStatusLog).where(InstallationStatusLog.installation_request_id.in_(list(returned.values())), InstallationStatusLog.action == "Location Return Requested").order_by(InstallationStatusLog.id.desc())).all():
        reasons.setdefault(entry.installation_request_id, entry.remarks)
    out = []
    for row in rows:
        returned_id = returned.get(row.id) if row.installation_status == "Not Requested" else None
        out.append(OrderItemOut(
            id=row.id,
            installation_auto_completed=row.installation_auto_completed,
            consignee_address_id=row.consignee_address_id,
            consignee_locked=row.id in consignee_locked_ids,
            returned_installation_id=returned_id,
            return_reason=reasons.get(returned_id),
            consignee=consignees.get(row.consignee_address_id),
            item_id=row.item_id,
            item_code=_resolve_item_code(db, row.item_id, row.item_code),
            item_name=_resolve_item_name(db, row.item_id),
            serial_count=_resolve_serial_count(db, row.item_id, row.item_code),
            serial_no=row.serial_no,
            serial_no_2=row.serial_no_2,
            item_qty=row.item_qty,
            pcb_warranty_years=row.pcb_warranty_years,
            component_warranty_years=row.component_warranty_years,
            machine_warranty_years=row.machine_warranty_years,
            free_service_count=row.free_service_count,
            dry_free_service_count=row.dry_free_service_count,
            wet_free_service_count=row.wet_free_service_count,
            service_consume_count=row.service_consume_count,
            installation_status=row.installation_status,
        ))
    return out


def _coerce_consignee_row(row: OrderConsigneeAddressCreate | dict) -> OrderConsigneeAddressCreate:
    if isinstance(row, OrderConsigneeAddressCreate):
        return row
    return OrderConsigneeAddressCreate.model_validate(row)


def _validate_consignee_rows(
    rows: list[OrderConsigneeAddressCreate | dict],
) -> list[OrderConsigneeAddressCreate]:
    validated: list[OrderConsigneeAddressCreate] = []
    for idx, raw in enumerate(rows, start=1):
        row = _coerce_consignee_row(raw)
        name = (row.consignee_name or "").strip()
        address = (row.address or "").strip()
        if not name:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Consignee address {idx}: Consignee name is required.",
            )
        if not address:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Consignee address {idx}: Address is required.",
            )
        if not row.contact:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Consignee address {idx}: Mobile number is required.")
        if not re.fullmatch(r"[0-9]{10}", row.contact):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Consignee address {idx}: Mobile number must contain exactly 10 digits (0-9).")
        validated.append(row)
    return validated


def _replace_consignee_addresses(
    db: Session,
    order_id: int,
    rows: list[OrderConsigneeAddressCreate],
) -> None:
    db.execute(select(Order.id).where(Order.id == order_id).with_for_update()).scalar_one()
    existing = {row.id: row for row in db.scalars(
        select(OrderConsigneeAddress).where(OrderConsigneeAddress.order_id == order_id)
    ).all()}
    retained = [row.id for row in rows if row.id is not None]
    if len(retained) != len(set(retained)) or any(row_id not in existing for row_id in retained):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid or duplicate consignee address for this order")
    removed = set(existing) - set(retained)
    if removed and db.scalar(select(OrderItem.id).where(OrderItem.consignee_address_id.in_(removed)).limit(1)):
        raise HTTPException(status.HTTP_409_CONFLICT, "A selected consignee cannot be removed. Clear or change its line item selections first.")
    for row_id in removed:
        db.delete(existing[row_id])
    for sort_order, row in enumerate(rows):
        target = existing[row.id] if row.id is not None else OrderConsigneeAddress(order_id=order_id)
        for field in ("consignee_name", "contact", "email", "city", "state", "address"):
            setattr(target, field, (getattr(row, field) or "").strip() or None)
        target.sort_order = sort_order
        db.add(target)
    db.flush()


def _load_consignee_addresses(db: Session, order_id: int) -> list[OrderConsigneeAddressOut]:
    rows = db.scalars(
        select(OrderConsigneeAddress)
        .where(OrderConsigneeAddress.order_id == order_id)
        .order_by(OrderConsigneeAddress.sort_order, OrderConsigneeAddress.id)
    ).all()
    return [OrderConsigneeAddressOut.model_validate(row) for row in rows]


def _hydrate_order(db: Session, order: Order) -> OrderOut:
    vendor = _resolve_vendor(db, order.vendor_id)
    return OrderOut(
        id=order.id,
        installation_required=order.installation_required,
        order_no=order.order_no,
        order_date=order.order_date,
        oem_bill_no=order.oem_bill_no,
        oem_bill_line_no=order.oem_bill_line_no,
        oem_bill_amount=float(order.oem_bill_amount) if order.oem_bill_amount is not None else None,
        oem_bill_qty=order.oem_bill_qty,
        boxes_per_unit=order.boxes_per_unit,
        material_receipt_confirmed_at=order.material_receipt_confirmed_at,
        material_receipt_confirmed_by=_resolve_user_name(db, order.material_receipt_confirmed_by_user_id),
        accounts_return_processed_at=order.accounts_return_processed_at,
        vendor_id=order.vendor_id,
        vendor_name=vendor.name_of_firm if vendor else None,
        vendor_code=vendor.vendor_code if vendor else None,
        vendor_gst_no=vendor.gst_no if vendor else None,
        vendor_email=vendor.email if vendor else None,
        vendor_contact_mobile=vendor.contact_mobile if vendor else None,
        customer_name=order.customer_name,
        customer_contact=order.customer_contact,
        customer_email=order.customer_email,
        customer_city=order.customer_city,
        customer_state=order.customer_state,
        customer_address=order.customer_address,
        market=order.market,
        csd_tier=order.csd_tier,
        courier_id=order.courier_id,
        courier_name=_resolve_courier_name(db, order.courier_id),
        freight_amount=float(order.freight_amount) if order.freight_amount is not None else None,
        return_lrn_no=order.return_lrn_no,
        return_freight_amount=float(order.return_freight_amount) if order.return_freight_amount is not None else None,
        lrn_no=order.lrn_no,
        vendor_bill_no=order.vendor_bill_no,
        vendor_bill_date=order.vendor_bill_date,
        status=order.status,
        expected_delivery_date=order.expected_delivery_date,
        actual_delivery_date=order.actual_delivery_date,
        order_file_path=order.order_file_path,
        created_by=order.created_by,
        created_at=order.created_at,
        updated_at=order.updated_at,
        items=_hydrate_items(db, order),
        consignee_addresses=_load_consignee_addresses(db, order.id),
    )


def _load_order(db: Session, user: User, order_id: int) -> Order:
    """Load an active order by id, check can_view; raise 404 on any failure."""
    order = db.get(Order, order_id)
    if order is None or order.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    if not can_act_on(db, user, "orders", "can_view", None):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    # If user is a vendor, ensure they can only load their own orders.
    if user.role == "vendor":
        if order.vendor_id not in _vendor_ids_for_user(db, user):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    return order


def _load_order_operations_edit(db: Session, user: User, order_id: int) -> Order:
    order = _load_order(db, user, order_id)
    # A vendor may set the consignee on their own order at any status, including after delivery: the
    # ship-to decides where the engineer goes for installation, which is requested after delivery.
    if not is_operations_admin(user) and not (user.role == "vendor" and order.vendor_id in _vendor_ids_for_user(db, user)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot change this order")
    # Serialize selection and address-list changes for this order.
    db.refresh(order, with_for_update=True)
    return order


def _validate_item_consignee(db: Session, order_id: int, consignee_id: int | None) -> None:
    if consignee_id is None:
        return
    consignee = db.scalar(select(OrderConsigneeAddress).where(
        OrderConsigneeAddress.id == consignee_id,
        OrderConsigneeAddress.order_id == order_id,
    ))
    if consignee is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Select a consignee belonging to this order")
    _validate_consignee_rows([OrderConsigneeAddressCreate.model_validate(consignee, from_attributes=True)])


@router.put("/{order_id}/consignee-addresses", response_model=OrderOut)
def update_consignee_addresses(
    order_id: int,
    body: OrderConsigneeAddressesUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    order = _load_order_operations_edit(db, user, order_id)
    _replace_consignee_addresses(db, order.id, _validate_consignee_rows(body.consignee_addresses))
    db.commit()
    return _hydrate_order(db, order)


@router.patch("/{order_id}/items/{item_id}/consignee", response_model=OrderOut)
def update_item_consignee(
    order_id: int,
    item_id: int,
    body: OrderItemConsigneeUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    order = _load_order_operations_edit(db, user, order_id)
    item = db.scalar(select(OrderItem).where(OrderItem.id == item_id, OrderItem.order_id == order.id))
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order line item not found")
    if body.consignee_address_id != item.consignee_address_id and item.id in _consignee_locked_item_ids(db, order.id):
        raise HTTPException(status.HTTP_409_CONFLICT, "Consignee is locked because an engineer has been assigned to this line item")
    _validate_item_consignee(db, order.id, body.consignee_address_id)
    item.consignee_address_id = body.consignee_address_id
    db.commit()
    return _hydrate_order(db, order)


@router.put("/{order_id}/installation-requirement", response_model=OrderOut)
def update_installation_requirement(
    order_id: int,
    body: OrderInstallationRequirementUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    order = _load_order_operations_edit(db, user, order_id)
    admin = is_system_admin(user) or is_sub_admin(user)
    if not admin and order.status not in {"Pending", "Shipped", "In Transit"}:
        raise HTTPException(status.HTTP_409_CONFLICT, "Vendor and Service users can change installation requirements only while Pending, Shipped or In Transit")
    order.installation_required = body.installation_required
    sync_order_installation_policy(db, order)
    db.commit()
    return _hydrate_order(db, order)


def _can_submit_serials(db: Session, user: User, order: Order) -> bool:
    """Vendors may resubmit serials only for their own orders.

    This keeps the generic order edit permission unchanged while allowing the
    cancel/send-back workflow to return control to the vendor.
    """
    if can_act_on(db, user, "orders", "can_edit", None):
        return True
    if user.role != "vendor":
        return False
    return order.vendor_id in _vendor_ids_for_user(db, user)


_vendor_profile_markets = vendor_profile_markets  # shared with the retag-on-profile-change logic


VENDOR_PENDING_ORDER_FIELDS = {
    "order_no",
    "order_date",
    "customer_name",
    "customer_contact",
    "customer_email",
    "customer_city",
    "customer_state",
    "customer_address",
    "market",
    "expected_delivery_date",
}

VENDOR_SHIPPED_ORDER_FIELDS = {
    "status",
    "lrn_no",
    "vendor_bill_no",
    "vendor_bill_date",
    "expected_delivery_date",
    "actual_delivery_date",
}

VENDOR_PRE_SHIPMENT_STATUSES = ("Pending",)
VENDOR_POST_SHIPMENT_STATUSES = ("Shipped", "In Transit", "Delivered", "Returned", "Completed")
# Every post-shipment status is locked against a vendor reverting to Pending (security review --
# this used to cover only Shipped/In Transit, so a vendor could revert from Delivered/Returned/
# Completed and regain customer/delivery edit rights on an order that may already be settled).
VENDOR_LOCKED_SHIPMENT_STATUSES = VENDOR_POST_SHIPMENT_STATUSES


def _vendor_cannot_revert_to_pending(order: Order, new_status: str | None) -> bool:
    if (new_status or "").strip() != "Pending":
        return False
    if not (order.oem_bill_no or "").strip():
        return False
    return (order.status or "").strip() in VENDOR_LOCKED_SHIPMENT_STATUSES


def _vendor_owns_order(db: Session, user: User, order: Order) -> bool:
    if user.role != "vendor":
        return False
    return order.vendor_id in _vendor_ids_for_user(db, user)


def _is_order_pre_shipment(order: Order) -> bool:
    return (order.status or "").strip() in VENDOR_PRE_SHIPMENT_STATUSES


def _is_order_post_shipment(order: Order) -> bool:
    return (order.status or "").strip() in VENDOR_POST_SHIPMENT_STATUSES


def _can_vendor_edit_pending_line_items(db: Session, user: User, order: Order) -> bool:
    return _vendor_owns_order(db, user, order) and _is_order_pre_shipment(order)


def _can_vendor_edit_shipped_fields(db: Session, user: User, order: Order) -> bool:
    return _vendor_owns_order(db, user, order) and _is_order_post_shipment(order)


def _order_ready_for_installation_submission(order: Order) -> bool:
    return order.status == "Delivered" and bool((order.oem_bill_no or "").strip())


ORDER_ITEM_CSV_PREFIX = [
    "ID",
    "Item ID",
    "Item Name",
    "Item Code",
]
ORDER_ITEM_CSV_SUFFIX = [
    "PCB Warranty",
    "Component Warranty",
    "Machine Warranty",
    "Free Services",
    "Dry Free Services",
    "Wet Free Services",
    "Installation Status",
]
SERIAL_CSV_COLUMN_NAMES = ("Serial Number 1", "Serial Number 2")


def _serial_columns_for_count(serial_column_count: int) -> list[str]:
    count = max(0, min(2, serial_column_count))
    return list(SERIAL_CSV_COLUMN_NAMES[:count])


def _build_order_item_csv_columns(serial_column_count: int) -> list[str]:
    return ORDER_ITEM_CSV_PREFIX + _serial_columns_for_count(serial_column_count) + ORDER_ITEM_CSV_SUFFIX


def _max_serial_count_for_order_items(db: Session, items: list[OrderItem]) -> int:
    if not items:
        return 0
    return max(_resolve_serial_count(db, item.item_id, item.item_code) for item in items)


# Backward-compatible static template (max serial columns). Prefer _build_order_item_csv_columns().
ORDER_ITEM_IMPORT_EXPORT_COLUMNS = _build_order_item_csv_columns(2)


def _can_manage_order_item_csv(user: User) -> bool:
    return is_operations_admin(user)


def _serialize_order_item_csv_row(
    db: Session,
    item: OrderItem,
    *,
    serial_column_count: int,
) -> list[str | int]:
    row: list[str | int] = [
        item.id,
        item.item_id or "",
        _resolve_item_name(db, item.item_id) or "",
        _resolve_item_code(db, item.item_id, item.item_code) or "",
    ]
    if serial_column_count >= 1:
        row.append(item.serial_no or "")
    if serial_column_count >= 2:
        row.append(item.serial_no_2 or "")
    row.extend([
        item.pcb_warranty_years if item.pcb_warranty_years is not None else "",
        item.component_warranty_years if item.component_warranty_years is not None else "",
        item.machine_warranty_years if item.machine_warranty_years is not None else "",
        item.free_service_count,
        item.dry_free_service_count,
        item.wet_free_service_count,
        item.installation_status or "",
    ])
    return row


def _clone_order_item_for_serial_row(source: OrderItem) -> OrderItem:
    return OrderItem(
        order_id=source.order_id,
        consignee_address_id=source.consignee_address_id,
        item_id=source.item_id,
        item_code=source.item_code,
        serial_no=None,
        serial_no_2=None,
        item_qty=1,
        pcb_warranty_years=source.pcb_warranty_years,
        component_warranty_years=source.component_warranty_years,
        machine_warranty_years=source.machine_warranty_years,
        free_service_count=source.free_service_count,
        dry_free_service_count=source.dry_free_service_count,
        wet_free_service_count=source.wet_free_service_count,
        service_consume_count=source.service_consume_count,
        installation_status="Not Requested",
    )


def _load_order_items_for_csv(db: Session, order_id: int, item_code: str | None = None) -> list[OrderItem]:
    stmt = select(OrderItem).where(OrderItem.order_id == order_id)
    if item_code:
        stmt = stmt.where(func.coalesce(OrderItem.item_code, "") == item_code)
    stmt = stmt.order_by(
        func.coalesce(OrderItem.item_code, ""),
        func.coalesce(OrderItem.id, 0),
    )
    return db.scalars(stmt).all()


def _normalize_serial(value: str | None) -> str:
    return (value or "").strip().lower()


def _find_global_serial_conflicts(
    db: Session,
    serials: set[str],
    *,
    exclude_item_ids: set[int] | None = None,
) -> dict[str, int]:
    normalized_serials = {serial for serial in serials if serial}
    if not normalized_serials:
        return {}

    stmt = select(OrderItem.id, OrderItem.serial_no, OrderItem.serial_no_2)
    if exclude_item_ids:
        stmt = stmt.where(~OrderItem.id.in_(exclude_item_ids))

    conflicts: dict[str, int] = {}
    for item_id, serial_1, serial_2 in db.execute(stmt).all():
        for serial_value in (serial_1, serial_2):
            normalized = _normalize_serial(serial_value)
            if normalized and normalized in normalized_serials and normalized not in conflicts:
                conflicts[normalized] = item_id
    return conflicts


def _validate_order_item_serials(
    db: Session,
    items: list[OrderItemCreate | OrderItemUpdate],
    *,
    exclude_item_ids: set[int] | None = None,
    require_serials: bool = True,
) -> None:
    serial_owners: dict[str, int] = {}

    for idx, item in enumerate(items, start=1):
        item_id = getattr(item, "id", None)
        item_code = getattr(item, "item_code", None)
        resolved_item_id = getattr(item, "item_id", None)
        serial_count = _resolve_serial_count(db, resolved_item_id, item_code)
        _validate_serial_fields_for_item(
            serial_count,
            item.serial_no,
            item.serial_no_2,
            row_label=f"Row {idx}",
            require_serials=require_serials,
        )
        row_serials: list[tuple[str, str, str]] = []
        for label, serial_value in (("Serial Number 1", item.serial_no), ("Serial Number 2", item.serial_no_2)):
            trimmed = (serial_value or "").strip()
            normalized = _normalize_serial(trimmed)
            if not normalized:
                continue
            row_serials.append((label, trimmed, normalized))

        if len({normalized for _, _, normalized in row_serials}) != len(row_serials):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Row {idx}: Serial Number 1 and Serial Number 2 cannot be the same",
            )

        for _label, display_value, normalized in row_serials:
            owner = serial_owners.get(normalized)
            if owner is not None and owner != (item_id or -idx):
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    f"Row {idx}: duplicate serial '{display_value}' already exists in this order payload",
                )
            serial_owners[normalized] = item_id or -idx

    global_conflicts = _find_global_serial_conflicts(
        db,
        set(serial_owners.keys()),
        exclude_item_ids=exclude_item_ids,
    )
    if global_conflicts:
        for idx, item in enumerate(items, start=1):
            for serial_value in (item.serial_no, item.serial_no_2):
                trimmed = (serial_value or "").strip()
                normalized = _normalize_serial(trimmed)
                if normalized and normalized in global_conflicts:
                    raise HTTPException(
                        status.HTTP_400_BAD_REQUEST,
                        f"Row {idx}: duplicate serial '{trimmed}' already exists in another order",
                    )


# ---------------------------------------------------------------------------
# IMPORTANT: fixed-path routes must come BEFORE /{order_id}
# ---------------------------------------------------------------------------

@router.get("/lookup/vendors")
def lookup_vendors(
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    # Every vendor's GST number and email go out here with no scoping -- fine for staff who pick a
    # vendor when creating an order, but a vendor login has no business reason to see every other
    # (competing) vendor's details, so it's scoped down to just their own record (still needed
    # client-side to auto-fill their own vendor_id/market) (security review).
    stmt = select(Vendor).where(Vendor.deleted_at.is_(None), Vendor.is_active == True)
    if _user.role == "vendor":
        own_ids = _vendor_ids_for_user(db, _user)
        stmt = stmt.where(Vendor.id.in_(own_ids)) if own_ids else stmt.where(False)
    rows = db.scalars(stmt.order_by(Vendor.name_of_firm)).all()
    return [
        {
            "id": v.id,
            "name": v.name_of_firm,
            "email": v.email,
            "vendor_code": v.vendor_code,
            "vendor_type": v.vendor_type,
            "gst_no": v.gst_no,
            "name_of_firm": v.name_of_firm,
            "state": v.state,
        }
        for v in rows
    ]


@router.get("/lookup/couriers")
def lookup_couriers(
    include_id: int | None = None,
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    """Active couriers only, for the New/Edit Order dropdown -- a deactivated courier is hidden from
    being picked for a new order, but pass its id as include_id (the order's current courier_id) so
    an order already on it doesn't lose the ability to show/keep its own courier in the dropdown."""
    conditions = [Courier.deleted_at.is_(None)]
    if include_id is not None:
        conditions = [Courier.deleted_at.is_(None), or_(Courier.is_active.is_(True), Courier.id == include_id)]
    else:
        conditions.append(Courier.is_active.is_(True))
    rows = db.scalars(
        select(Courier)
        .where(*conditions)
        .order_by(Courier.courier_name)
    ).all()
    return [{"id": c.id, "name": c.courier_name, "courier_type": c.courier_type, "is_active": c.is_active} for c in rows]


@router.get("/lookup/items")
def lookup_items(
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_user),
):
    rows = db.scalars(
        select(ItemMaster)
        .where(ItemMaster.deleted_at.is_(None))
        .order_by(ItemMaster.item_name)
    ).all()
    return [
        {
            "id": i.id,
            "item_code": i.item_code,
            "item_name": i.item_name,
            "serial_count": i.serial_count,
        }
        for i in rows
    ]


@router.get("/search/autocomplete", response_model=list[OrderAutocompleteSuggestion])
def autocomplete_orders(
    q: str = Query(..., min_length=1),
    limit: int = Query(10, ge=1, le=20),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not can_act_on(db, user, "orders", "can_view", None):
        return []

    query = _trimmed_query(q)
    if len(query) < 2:
        return []

    vendor_ids = _vendor_ids_for_user(db, user)
    rank_expressions = _autocomplete_rank_expressions(query)
    stmt = (
        select(
            Order.id.label("order_id"),
            Order.order_no,
            Order.oem_bill_no,
            Order.vendor_id,
            Vendor.vendor_code,
            Vendor.name_of_firm.label("vendor_name"),
            Order.customer_name,
            Order.customer_contact,
            *[expr.label(f"{field}_rank") for field, expr in rank_expressions],
        )
        .select_from(Order)
        .join(Vendor, Order.vendor_id == Vendor.id, isouter=True)
        .where(Order.deleted_at.is_(None))
    )
    stmt = _apply_order_visibility(stmt, user, vendor_ids)
    stmt = _apply_order_search_filter(stmt, query)
    stmt = stmt.order_by(
        *[expr for _, expr in rank_expressions],
        desc(Order.created_at),
        desc(Order.id),
    ).limit(limit)

    rows = db.execute(stmt).all()
    out: list[OrderAutocompleteSuggestion] = []
    for row in rows:
        best_field = min(
            ((field, getattr(row, f"{field}_rank")) for field, _ in rank_expressions),
            key=lambda item: item[1],
        )[0]
        out.append(
            OrderAutocompleteSuggestion(
                order_id=row.order_id,
                order_no=row.order_no,
                oem_bill_no=row.oem_bill_no,
                vendor_id=row.vendor_id,
                vendor_code=row.vendor_code,
                vendor_name=row.vendor_name,
                customer_name=row.customer_name,
                customer_contact=row.customer_contact,
                match_field=best_field,
                display_label=_display_order_suggestion(row),
            )
        )
    return out


@router.get("/export")
def export_csv(
    status_filter: Literal[ORDER_STATUSES] | None = Query(None, alias="status"),  # type: ignore[valid-type]
    search: str | None = None,
    market: str | None = None,
    csd_tier: str | None = None,
    vendor_id: int | None = None,
    order_id: int | None = None,
    order_no: str | None = None,
    mobile: str | None = None,
    email: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not can_act_on(db, user, "orders", "can_export", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot export orders")

    vendor_ids = _vendor_ids_for_user(db, user)
    stmt = (
        select(Order)
        .select_from(Order)
        .join(Vendor, Order.vendor_id == Vendor.id, isouter=True)
        .where(Order.deleted_at.is_(None))
    )
    stmt = _apply_order_visibility(stmt, user, vendor_ids)
    if status_filter:
        stmt = stmt.where(Order.status == status_filter)
    if market:
        stmt = stmt.where(Order.market == market)
    stmt = _apply_csd_tier_filter(stmt, market, csd_tier)
    stmt = _apply_order_search_filter(stmt, search)
    if vendor_id:
        stmt = stmt.where(Order.vendor_id == vendor_id)
    stmt = _apply_order_box_filters(stmt, order_id, order_no, mobile, email)
    if order_id is None:
        stmt = registered_between(stmt, Order.created_at, date_from, date_to)
    if user.role == "vendor" and not vendor_ids:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Orders not found")
    stmt = stmt.order_by(desc(Order.created_at))

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "ID", "Order No", "Date", "OEM Bill", "Status",
        "Vendor", "Courier", "Customer", "City",
        "LRN No", "Expected Delivery",
    ])
    for o in db.scalars(stmt).all():
        writer.writerow([
            o.id,
            o.order_no,
            o.order_date.isoformat() if o.order_date else "",
            o.oem_bill_no or "",
            o.status,
            _resolve_vendor_name(db, o.vendor_id) or "",
            _resolve_courier_name(db, o.courier_id) or "",
            o.customer_name or "",
            o.customer_city or "",
            o.lrn_no or "",
            o.expected_delivery_date.isoformat() if o.expected_delivery_date else "",
        ])
    buf.seek(0)
    filename = f"orders_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    return StreamingResponse(
        iter([buf.read()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# Collection endpoints
# ---------------------------------------------------------------------------

@router.get("/status-counts")
def status_counts(
    search: str | None = None,
    vendor_id: int | None = None,
    market: str | None = None,
    csd_tier: str | None = None,
    order_id: int | None = None,
    order_no: str | None = None,
    mobile: str | None = None,
    email: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """The tiles above the order list: how many orders are in each status, for the same filters as the list
    (everything except the status itself), so a tile always equals the rows the list shows when it is pressed."""
    empty = {"total": 0, "counts": {s: 0 for s in ORDER_STATUSES}}
    if not can_act_on(db, user, "orders", "can_view", None):
        return empty
    vendor_ids = _vendor_ids_for_user(db, user)
    if user.role == "vendor" and not vendor_ids:
        return empty
    stmt = (
        select(Order.status, func.count(Order.id))
        .select_from(Order)
        .join(Vendor, Order.vendor_id == Vendor.id, isouter=True)
        .where(Order.deleted_at.is_(None))
    )
    stmt = _apply_order_visibility(stmt, user, vendor_ids)
    if vendor_id:
        stmt = stmt.where(Order.vendor_id == vendor_id)
    if market:
        stmt = stmt.where(Order.market == market)
    stmt = _apply_csd_tier_filter(stmt, market, csd_tier)
    stmt = _apply_order_search_filter(stmt, search)
    stmt = _apply_order_box_filters(stmt, order_id, order_no, mobile, email)
    if order_id is None:
        stmt = registered_between(stmt, Order.created_at, date_from, date_to)
    rows = db.execute(stmt.group_by(Order.status)).all()
    counts = {s: 0 for s in ORDER_STATUSES}
    for status_value, n in rows:
        counts[status_value] = int(n)
    return {"total": sum(counts.values()), "counts": counts}


@router.get("", response_model=OrderListResponse)
def list_orders(
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=200),
    status_filter: Literal[ORDER_STATUSES] | None = Query(None, alias="status"),  # type: ignore[valid-type]
    search: str | None = None,
    vendor_id: int | None = None,
    market: str | None = None,
    csd_tier: str | None = None,
    order_id: int | None = None,
    order_no: str | None = None,
    mobile: str | None = None,
    email: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not can_act_on(db, user, "orders", "can_view", None):
        return OrderListResponse(items=[], total=0, page=page, per_page=per_page, total_item_quantity=0, item_quantity_summary=[])

    vendor_ids = _vendor_ids_for_user(db, user)
    stmt = (
        select(Order)
        .select_from(Order)
        .join(Vendor, Order.vendor_id == Vendor.id, isouter=True)
        .where(Order.deleted_at.is_(None))
    )
    stmt = _apply_order_visibility(stmt, user, vendor_ids)
    if user.role == "vendor" and not vendor_ids:
        return OrderListResponse(items=[], total=0, page=page, per_page=per_page, total_item_quantity=0, item_quantity_summary=[])
    if vendor_id:
        stmt = stmt.where(Order.vendor_id == vendor_id)
    if status_filter:
        stmt = stmt.where(Order.status == status_filter)
    if market:
        stmt = stmt.where(Order.market == market)
    stmt = _apply_csd_tier_filter(stmt, market, csd_tier)
    stmt = _apply_order_search_filter(stmt, search)
    stmt = _apply_order_box_filters(stmt, order_id, order_no, mobile, email)
    if order_id is None:  # an exact ID is found whatever the dates say
        stmt = registered_between(stmt, Order.created_at, date_from, date_to)
    stmt = stmt.order_by(desc(Order.created_at))

    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.offset((page - 1) * per_page).limit(per_page)).all()
    filtered_order_ids = db.scalars(select(stmt.subquery().c.id)).all()

    # Build vendor/courier lookup maps for this page (avoid N+1)
    vendor_ids = {o.vendor_id for o in rows if o.vendor_id}
    courier_ids = {o.courier_id for o in rows if o.courier_id}
    order_ids = [o.id for o in rows]

    item_code_map: dict[int, list[str]] = {}
    if order_ids:
        item_rows = db.execute(
            select(
                OrderItem.order_id,
                func.coalesce(OrderItem.item_code, ItemMaster.item_code).label("item_code")
            )
            .join(ItemMaster, OrderItem.item_id == ItemMaster.id, isouter=True)
            .where(OrderItem.order_id.in_(order_ids))
            .order_by(OrderItem.order_id, OrderItem.id)
        ).all()
        for order_id, item_code in item_rows:
            if item_code:
                item_code_map.setdefault(order_id, []).append(item_code)

    vendor_map: dict[int, str] = {}
    if vendor_ids:
        for v in db.scalars(select(Vendor).where(Vendor.id.in_(vendor_ids))).all():
            vendor_map[v.id] = v.name_of_firm

    courier_map: dict[int, str] = {}
    if courier_ids:
        for c in db.scalars(select(Courier).where(Courier.id.in_(courier_ids))).all():
            courier_map[c.id] = c.courier_name

    total_item_quantity = 0
    item_quantity_summary: list[OrderItemQuantitySummary] = []
    if filtered_order_ids:
        summary_rows = db.execute(
            select(
                func.coalesce(ItemMaster.item_name, OrderItem.item_code, "Unassigned").label("item_label"),
                func.sum(OrderItem.item_qty).label("total_qty"),
            )
            .select_from(OrderItem)
            .join(ItemMaster, OrderItem.item_id == ItemMaster.id, isouter=True)
            .where(OrderItem.order_id.in_(filtered_order_ids))
            .group_by(func.coalesce(ItemMaster.item_name, OrderItem.item_code, "Unassigned"))
            .order_by(desc(func.sum(OrderItem.item_qty)), func.coalesce(ItemMaster.item_name, OrderItem.item_code, "Unassigned"))
        ).all()
        item_quantity_summary = [
            OrderItemQuantitySummary(label=item_label, quantity=int(total_qty or 0))
            for item_label, total_qty in summary_rows
        ]
        total_item_quantity = sum(row.quantity for row in item_quantity_summary)

    items = []
    for o in rows:
        codes = list(dict.fromkeys(item_code_map.get(o.id, [])))
        items.append(
            OrderListItem(
                id=o.id,
                order_no=o.order_no,
                order_date=o.order_date,
                oem_bill_no=o.oem_bill_no,
                status=o.status,
                order_file_path=o.order_file_path,
                item_code=", ".join(codes) if codes else None,
                vendor_name=vendor_map.get(o.vendor_id) if o.vendor_id else None,
                courier_name=courier_map.get(o.courier_id) if o.courier_id else None,
                customer_name=o.customer_name,
                customer_city=o.customer_city,
                expected_delivery_date=o.expected_delivery_date,
                created_at=o.created_at,
            )
        )
    return OrderListResponse(
        items=items,
        total=total,
        page=page,
        per_page=per_page,
        total_item_quantity=total_item_quantity,
        item_quantity_summary=item_quantity_summary,
    )


@router.post("", response_model=OrderOut, status_code=status.HTTP_201_CREATED)
async def create_order(
    background_tasks: BackgroundTasks,
    payload: str = Form(...),
    document: UploadFile | None = File(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not can_act_on(db, user, "orders", "can_create", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot create orders")

    try:
        body = OrderCreate.model_validate_json(payload)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Invalid order payload: {e}")

    vendor_id = body.vendor_id
    if user.role == "vendor":
        if body.oem_bill_no:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Vendors cannot add OEM bill details")
        if body.status != "Pending":
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Delivery Status cannot be changed during order creation")
        if body.courier_id is not None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Courier cannot be set during order creation")
        if body.lrn_no and body.lrn_no.strip():
            raise HTTPException(status.HTTP_403_FORBIDDEN, "LRN Number cannot be set during order creation")
        linked_vendor_ids = _vendor_ids_for_user(db, user)
        if not linked_vendor_ids:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Vendor account is not linked to a vendor record")
        if body.vendor_id is not None and body.vendor_id in linked_vendor_ids:
            vendor_id = body.vendor_id
        else:
            vendor_id = linked_vendor_ids[0]

        # Market comes from this vendor login's own profile, not picked by hand -- they are the only
        # people who punch orders, so their profile is the one place that needs to be marked.
        profile_markets = _vendor_profile_markets(user)
        if profile_markets:
            if body.market and body.market not in profile_markets:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "That market is not set on your vendor profile")
            if len(profile_markets) == 1:
                body.market = profile_markets[0]
            elif not body.market:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Choose which of your markets this order is for")

        # The buyer tier is set by Sales/Admin after the fact, not by the vendor punching the order.
        body.csd_tier = None

    if not valid_csd_tier(body.market, body.csd_tier):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That buyer tier does not apply to this market")

    # Check order_no uniqueness (only when provided, since it's optional)
    if body.order_no:
        existing = db.scalar(select(Order).where(Order.order_no == body.order_no))
        if existing:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Order No '{body.order_no}' already exists")

    if body.lrn_no and body.lrn_no.strip():
        existing = db.scalar(select(Order).where(Order.lrn_no == body.lrn_no.strip(), Order.deleted_at.is_(None)))
        if existing:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"LRN No '{body.lrn_no.strip()}' is already used on order {existing.order_no or existing.id}")

    if document is None or not document.filename:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Order Document is required")

    if not body.items:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "At least one item is required")
    for idx, item_data in enumerate(body.items, start=1):
        if item_data.item_id is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Item Name is required")
        if item_data.item_qty is None or item_data.item_qty < 1:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Item Qty is required")
        if item_data.pcb_warranty_years is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: PCB Warranty is required")
        if item_data.component_warranty_years is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Component Warranty is required")
        if item_data.machine_warranty_years is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Machine Warranty is required")
        if item_data.free_service_count is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Free Service is required")
        if item_data.dry_free_service_count is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Dry Free Service is required")
        if item_data.wet_free_service_count is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Wet Free Service is required")
        if item_data.dry_free_service_count + item_data.wet_free_service_count > 4:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Dry and wet free services cannot exceed 4 total")

    contact_problem = contact_error(body.customer_contact)
    if contact_problem:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Cannot save yet: " + contact_problem + ".")

    order_file_path = None
    if document is not None and document.filename:
        order_file_path = await save_upload(document, module="orders")

    for item_data in body.items:
        if item_data.free_service_count > 4:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Free service count cannot exceed 4")

    _validate_order_item_serials(db, body.items or [], require_serials=user.role != "vendor")

    order = Order(
        order_no=body.order_no,
        order_date=body.order_date or date.today(),
        oem_bill_no=body.oem_bill_no,
        vendor_id=vendor_id,
        customer_name=body.customer_name,
        customer_contact=body.customer_contact,
        customer_email=body.customer_email,
        customer_city=body.customer_city,
        customer_state=body.customer_state,
        customer_address=body.customer_address,
        market=body.market,
        csd_tier=body.csd_tier,
        courier_id=_ensure_active_courier(db, body.courier_id),
        lrn_no=body.lrn_no,
        vendor_bill_no=body.vendor_bill_no,
        vendor_bill_date=body.vendor_bill_date,
        status=body.status,
        expected_delivery_date=body.expected_delivery_date,
        order_file_path=order_file_path,
        created_by=user.id,
    )
    rule_errors = order_rule_errors(order)
    if rule_errors:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Cannot save yet: " + "; ".join(rule_errors) + ".")
    db.add(order)
    db.flush()  # get order.id

    consignee_rows = _validate_consignee_rows(body.consignee_addresses or [])
    if consignee_rows:
        _replace_consignee_addresses(db, order.id, consignee_rows)

    for item_data in body.items:
        resolved_item_code = _resolve_item_code(db, item_data.item_id, item_data.item_code)
        _validate_item_consignee(db, order.id, item_data.consignee_address_id)
        for unit_idx in range(item_data.item_qty):
            order_item = OrderItem(
                order_id=order.id,
                consignee_address_id=item_data.consignee_address_id,
                item_id=item_data.item_id,
                item_code=resolved_item_code,
                serial_no=item_data.serial_no if unit_idx == 0 else None,
                serial_no_2=item_data.serial_no_2 if unit_idx == 0 else None,
                item_qty=1,
                pcb_warranty_years=item_data.pcb_warranty_years,
                component_warranty_years=item_data.component_warranty_years,
                machine_warranty_years=item_data.machine_warranty_years,
                free_service_count=item_data.dry_free_service_count + item_data.wet_free_service_count,
                dry_free_service_count=item_data.dry_free_service_count,
                wet_free_service_count=item_data.wet_free_service_count,
            )
            db.add(order_item)
            db.flush()
            if order_item.serial_no:
                create_serial_history_event(
                    db,
                    serial_no=order_item.serial_no,
                    serial_no_2=order_item.serial_no_2,
                    order_item_id=order_item.id,
                    event_type=EVENT_TYPES["ORDER"],
                    event_subtype="ORDER_CREATED",
                    event_at=order.created_at,
                    performed_by_user_id=user.id,
                    performed_by_name=user.name,
                    source_table="orders",
                    source_id=order.id,
                    title="Order created",
                    description=f"Order {order.order_no or order.id} created with status {order.status}.",
                    metadata={
                        "order_no": order.order_no,
                        "customer_name": order.customer_name,
                        "status": order.status,
                        "expected_delivery_date": order.expected_delivery_date.isoformat() if order.expected_delivery_date else None,
                    },
                )

    db.commit()
    db.refresh(order)
    if order.vendor_id and user.role != "vendor":
        vendor = db.get(Vendor, order.vendor_id)
        if vendor is not None:
            notify_vendor_new_order(background_tasks, vendor=vendor, order=order)
    if order.status == "Delivered":
        notify_customer_order_delivered(background_tasks, order)
    return _hydrate_order(db, order)


# ---------------------------------------------------------------------------
# Single-item endpoints â€” MUST come after fixed-path routes
# ---------------------------------------------------------------------------

@router.get("/{order_id}", response_model=OrderOut)
def get_order(
    order_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Accounts and Audit work from the ledger and may open the order behind a ledger line, to read it only.
    if (user.role or "").strip().lower() in {"accounts", "audit"}:
        order = db.get(Order, order_id)
        if order is None or order.deleted_at is not None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
        return _hydrate_order(db, order)
    order = _load_order(db, user, order_id)
    return _hydrate_order(db, order)


@router.get("/{order_id}/items/export")
def export_order_items_csv(
    order_id: int,
    item_code: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    order = _load_order(db, user, order_id)
    if not _can_manage_order_item_csv(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admin or incool users can export line items")

    rows = _load_order_items_for_csv(db, order.id, item_code=item_code)
    serial_column_count = _max_serial_count_for_order_items(db, rows)
    columns = _build_order_item_csv_columns(serial_column_count)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(columns)
    for row in rows:
        writer.writerow(_serialize_order_item_csv_row(db, row, serial_column_count=serial_column_count))
    buf.seek(0)
    suffix = f"_{item_code}" if item_code else "_all"
    filename = f"order_{order.id}_items{suffix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
    return StreamingResponse(
        iter([buf.read()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/{order_id}/items/import", response_model=OrderOut)
async def import_order_items_csv(
    order_id: int,
    file: UploadFile = File(...),
    item_code: str | None = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    order = _load_order(db, user, order_id)
    if not _can_manage_order_item_csv(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admin or incool users can import line items")
    if not file.filename:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "CSV file is required")

    from app.services.file_service import read_csv_upload

    content = await read_csv_upload(file)
    text = content.decode("utf-8-sig")

    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "CSV header is missing")

    required = {"ID"}
    missing = required - set(reader.fieldnames)
    if missing:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"CSV is missing required columns: {', '.join(sorted(missing))}")

    existing_items = {item.id: item for item in _load_order_items_for_csv(db, order.id)}
    template_items = list(existing_items.values())
    updated = 0
    created = 0
    touched_items: list[tuple[int, OrderItem]] = []
    touched_item_ids: set[int] = set()
    used_existing_ids: set[int] = set()
    for idx, row in enumerate(reader, start=2):
        raw_id = (row.get("ID") or "").strip()
        item_id_key: int | None = None
        if raw_id and raw_id.lower() not in {"new", "add"}:
            try:
                item_id_key = int(raw_id)
            except ValueError:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Row {idx}: invalid ID '{raw_id}'")
        if item_id_key is None:
            raw_item_code_for_template = (row.get("Item Code") or item_code or "").strip()
            raw_item_id_for_template = (row.get("Item ID") or "").strip()
            template = next(
                (
                    existing
                    for existing in template_items
                    if not raw_item_code_for_template or (existing.item_code or "") == raw_item_code_for_template
                ),
                None,
            )
            item = _clone_order_item_for_serial_row(template) if template else OrderItem(
                order_id=order.id,
                item_qty=1,
                free_service_count=0,
                dry_free_service_count=0,
                wet_free_service_count=0,
                installation_status="Not Requested",
            )
            if raw_item_id_for_template:
                try:
                    item.item_id = int(raw_item_id_for_template)
                except ValueError:
                    raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Row {idx}: invalid Item ID '{raw_item_id_for_template}'")
            item.item_code = _resolve_item_code(db, item.item_id, raw_item_code_for_template)
            db.add(item)
            db.flush()
            created += 1
        else:
            item = existing_items.get(item_id_key)
            if item is None:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Row {idx}: order item {item_id_key} was not found")
            if item_id_key in used_existing_ids:
                item = _clone_order_item_for_serial_row(item)
                db.add(item)
                db.flush()
                created += 1
            else:
                used_existing_ids.add(item_id_key)
                updated += 1
        if item_code and (item.item_code or "") != item_code:
            actual_item_code = item.item_code or "UNASSIGNED"
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Row {idx}: order item {item_id_key} belongs to item code {actual_item_code}, but you are importing into item code {item_code}",
            )

        raw_item_id = (row.get("Item ID") or "").strip()
        if raw_item_id:
            try:
                item.item_id = int(raw_item_id)
            except ValueError:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Row {idx}: invalid Item ID '{raw_item_id}'")
        raw_item_code = (row.get("Item Code") or "").strip()
        item.item_code = _resolve_item_code(db, item.item_id, raw_item_code or item.item_code)
        serial_count = _resolve_serial_count(db, item.item_id, item.item_code)
        serial_1 = (row.get("Serial Number 1") or "").strip()
        serial_2 = (row.get("Serial Number 2") or "").strip()
        if serial_count < 1 and (serial_1 or serial_2):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Row {idx}: serial numbers are not used for item code {item.item_code or 'UNKNOWN'}",
            )
        if serial_count < 2 and serial_2:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Row {idx}: Serial Number 2 is not used for this item code",
            )
        _validate_serial_fields_for_item(
            serial_count,
            serial_1,
            serial_2,
            row_label=f"Row {idx}",
        )
        item.serial_no = serial_1 or None
        item.serial_no_2 = serial_2 or None

        def parse_optional_int(column: str) -> int | None:
            raw = (row.get(column) or "").strip()
            if raw == "":
                return None
            try:
                return int(raw)
            except ValueError:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Row {idx}: invalid {column} '{raw}'")

        item.pcb_warranty_years = parse_optional_int("PCB Warranty")
        item.component_warranty_years = parse_optional_int("Component Warranty")
        item.machine_warranty_years = parse_optional_int("Machine Warranty")
        free_services = parse_optional_int("Free Services")
        dry_free_services = parse_optional_int("Dry Free Services")
        wet_free_services = parse_optional_int("Wet Free Services")
        if dry_free_services is not None:
            if dry_free_services < 0 or dry_free_services > 4:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Row {idx}: Dry Free Services must be between 0 and 4")
            item.dry_free_service_count = dry_free_services
        if wet_free_services is not None:
            if wet_free_services < 0 or wet_free_services > 4:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Row {idx}: Wet Free Services must be between 0 and 4")
            item.wet_free_service_count = wet_free_services
        has_split_free_services = dry_free_services is not None or wet_free_services is not None
        if has_split_free_services:
            total_free_services = (item.dry_free_service_count or 0) + (item.wet_free_service_count or 0)
            if total_free_services > 4:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Row {idx}: Dry and Wet Free Services cannot exceed 4 total")
            item.free_service_count = total_free_services
        elif free_services is not None:
            if free_services < 0 or free_services > 4:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Row {idx}: Free Services must be between 0 and 4")
            item.free_service_count = free_services
        raw_status = (row.get("Installation Status") or "").strip()
        item.installation_status = raw_status or "Not Requested"
        item.item_qty = 1
        existing_items[item.id] = item
        touched_item_ids.add(item.id)
        touched_items.append((idx, item))

    serial_owners: dict[str, tuple[int, int]] = {}
    for existing in existing_items.values():
        if existing.id in touched_item_ids:
            continue
        for serial_value in (existing.serial_no, existing.serial_no_2):
            normalized = _normalize_serial(serial_value)
            if not normalized:
                continue
            serial_owners[normalized] = (existing.id, 0)

    for row_idx, item in touched_items:
        row_serials: list[tuple[str, str]] = []
        for label, serial_value in (("Serial Number 1", item.serial_no), ("Serial Number 2", item.serial_no_2)):
            normalized = _normalize_serial(serial_value)
            if not normalized:
                continue
            row_serials.append((label, normalized))

        if len({normalized for _, normalized in row_serials}) != len(row_serials):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Row {row_idx}: Serial Number 1 and Serial Number 2 cannot be the same",
            )

        for label, normalized in row_serials:
            owner = serial_owners.get(normalized)
            if owner is not None and owner[0] != item.id:
                conflict_row = owner[1]
                if conflict_row:
                    raise HTTPException(
                        status.HTTP_400_BAD_REQUEST,
                        f"Row {row_idx}: duplicate serial '{normalized}' already used in row {conflict_row}",
                    )
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    f"Row {row_idx}: duplicate serial '{normalized}' already exists on this order",
                )
            serial_owners[normalized] = (item.id, row_idx)

    global_conflicts = _find_global_serial_conflicts(
        db,
        set(serial_owners.keys()),
        exclude_item_ids=set(existing_items.keys()),
    )
    if global_conflicts:
        for row_idx, item in touched_items:
            for serial_value in (item.serial_no, item.serial_no_2):
                normalized = _normalize_serial(serial_value)
                if normalized and normalized in global_conflicts:
                    raise HTTPException(
                        status.HTTP_400_BAD_REQUEST,
                        f"Row {row_idx}: duplicate serial '{serial_value}' already exists in another order",
                    )

    sync_order_installation_policy(db, order)
    db.commit()
    db.refresh(order)
    hydrated = _hydrate_order(db, order)
    hydrated_msg = f"{updated} row(s) updated, {created} row(s) added from CSV"
    hydrated.__dict__["import_message"] = hydrated_msg
    return hydrated


def _add_items_to_order(
    db: Session,
    order: Order,
    items: list[OrderItemCreate],
    *,
    user: User,
    require_serials: bool,
) -> None:
    _validate_order_item_serials(db, items, require_serials=require_serials)
    for item_data in items:
        _validate_item_consignee(db, order.id, item_data.consignee_address_id)
        if item_data.free_service_count > 4:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Free service count cannot exceed 4")
        resolved_item_code = _resolve_item_code(db, item_data.item_id, item_data.item_code)
        dry_count = item_data.dry_free_service_count if item_data.dry_free_service_count is not None else 0
        wet_count = item_data.wet_free_service_count if item_data.wet_free_service_count is not None else 0
        for unit_idx in range(item_data.item_qty):
            order_item = OrderItem(
                order_id=order.id,
                consignee_address_id=item_data.consignee_address_id,
                item_id=item_data.item_id,
                item_code=resolved_item_code,
                serial_no=item_data.serial_no if unit_idx == 0 else None,
                serial_no_2=item_data.serial_no_2 if unit_idx == 0 else None,
                item_qty=1,
                pcb_warranty_years=item_data.pcb_warranty_years,
                component_warranty_years=item_data.component_warranty_years,
                machine_warranty_years=item_data.machine_warranty_years,
                free_service_count=dry_count + wet_count,
                dry_free_service_count=dry_count,
                wet_free_service_count=wet_count,
            )
            db.add(order_item)
            db.flush()
            if order_item.serial_no:
                create_serial_history_event(
                    db,
                    serial_no=order_item.serial_no,
                    serial_no_2=order_item.serial_no_2,
                    order_item_id=order_item.id,
                    event_type=EVENT_TYPES["ORDER"],
                    event_subtype="ORDER_CREATED",
                    event_at=order.created_at,
                    performed_by_user_id=user.id,
                    performed_by_name=user.name,
                    source_table="orders",
                    source_id=order.id,
                    title="Order line item added",
                    description=f"Order {order.order_no or order.id} line item updated.",
                    metadata={
                        "order_no": order.order_no,
                        "customer_name": order.customer_name,
                        "status": order.status,
                    },
                )


def _validate_vendor_line_items_payload(items: list[OrderItemCreate]) -> None:
    if not items:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "At least one item is required")
    for idx, item_data in enumerate(items, start=1):
        if item_data.item_id is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Item Name is required")
        if item_data.item_qty is None or item_data.item_qty < 1:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Item Qty is required")
        if item_data.pcb_warranty_years is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: PCB Warranty is required")
        if item_data.component_warranty_years is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Component Warranty is required")
        if item_data.machine_warranty_years is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Machine Warranty is required")
        if item_data.free_service_count is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Free Service is required")
        if item_data.dry_free_service_count is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Dry Free Service is required")
        if item_data.wet_free_service_count is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Wet Free Service is required")
        if item_data.dry_free_service_count + item_data.wet_free_service_count > 4:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Item {idx}: Dry and wet free services cannot exceed 4 total")


@router.put("/{order_id}/vendor-line-items", response_model=OrderOut)
def replace_vendor_pending_line_items(
    order_id: int,
    body: OrderVendorLineItemsReplace,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    order = _load_order(db, user, order_id)
    if not _can_vendor_edit_pending_line_items(db, user, order):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Vendors can edit line items only for their own Pending orders",
        )

    existing_items = db.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
    blocked = [item for item in existing_items if (item.installation_status or "").strip() != "Not Requested"]
    if blocked:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Line items cannot be changed after installation requests have been submitted",
        )

    _validate_vendor_line_items_payload(body.items)
    for item in existing_items:
        db.delete(item)
    db.flush()
    _add_items_to_order(db, order, body.items, user=user, require_serials=False)
    sync_order_installation_policy(db, order)
    db.commit()
    db.refresh(order)
    return _hydrate_order(db, order)


@router.put("/{order_id}", response_model=OrderOut)
def update_order(
    order_id: int,
    body: OrderUpdate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    order = _load_order(db, user, order_id)
    db.refresh(order, with_for_update=True)
    can_edit_order = can_act_on(db, user, "orders", "can_edit", None)
    can_vendor_pending = _can_vendor_edit_pending_line_items(db, user, order)
    can_vendor_shipped = _can_vendor_edit_shipped_fields(db, user, order)
    if not can_edit_order and not can_vendor_shipped and not can_vendor_pending:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot edit orders")

    old_status = order.status
    data = body.model_dump(exclude_unset=True)
    if user.role == "vendor":
        if can_vendor_pending:
            disallowed_fields = [field for field in data if field not in VENDOR_PENDING_ORDER_FIELDS]
            for field in disallowed_fields:
                data.pop(field, None)
            if "market" in data:
                profile_markets = _vendor_profile_markets(user)
                if profile_markets and data["market"] and data["market"] not in profile_markets:
                    raise HTTPException(status.HTTP_400_BAD_REQUEST, "That market is not set on your vendor profile")
            if "status" in data and data["status"] != order.status:
                raise HTTPException(status.HTTP_403_FORBIDDEN, "Vendors cannot change delivery status before the order is shipped")
            if data.get("items") is not None:
                raise HTTPException(status.HTTP_403_FORBIDDEN, "Use Edit Line Items while the order is Pending")
            if data.get("order_no"):
                existing = db.scalar(
                    select(Order).where(Order.order_no == data["order_no"], Order.id != order.id)
                )
                if existing:
                    raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Order No '{data['order_no']}' already exists")
        elif can_vendor_shipped:
            if "status" in data and data["status"] != order.status and not (order.oem_bill_no or "").strip():
                raise HTTPException(status.HTTP_403_FORBIDDEN, "Delivery Status can be updated only after the OEM Bill is available")
            if "status" in data:
                step_error = vendor_transition_error(order.status, data.get("status"))
                if step_error:
                    raise HTTPException(status.HTTP_403_FORBIDDEN, step_error)
            if "status" in data and _vendor_cannot_revert_to_pending(order, data.get("status")):
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    "Cannot set status back to Pending after the order is shipped or in transit with an OEM bill",
                )
            disallowed_fields = [field for field in data if field not in VENDOR_SHIPPED_ORDER_FIELDS]
            for field in disallowed_fields:
                data.pop(field, None)
            if data.get("items") is not None:
                raise HTTPException(status.HTTP_403_FORBIDDEN, "Vendors cannot update order items after the order is shipped")
        else:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot edit orders")
        if order.status != "Pending" and "oem_bill_no" in data and data["oem_bill_no"] not in (None, ""):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Vendors cannot update OEM bill details")

    if "market" in data or "csd_tier" in data:
        next_market = data.get("market", order.market)
        next_tier = data.get("csd_tier", order.csd_tier)
        if not valid_csd_tier(next_market, next_tier):
            if "market" in data and "csd_tier" not in data:
                data["csd_tier"] = None  # market changed away from csd/gem -- the old tier no longer applies
            else:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "That buyer tier does not apply to this market")

    item_updates = data.pop("items", None)
    consignee_updates = data.pop("consignee_addresses", None)
    order_expected_delivery_before = order.expected_delivery_date
    vendor_notify_fields: dict[str, object] = {}

    for lrn_field in ("lrn_no", "return_lrn_no"):
        lrn_value = data.get(lrn_field)
        if lrn_value and lrn_value.strip():
            dup = db.scalar(
                select(Order).where(
                    getattr(Order, lrn_field) == lrn_value.strip(), Order.id != order.id, Order.deleted_at.is_(None),
                )
            )
            if dup:
                field_label = "Return LR No" if lrn_field == "return_lrn_no" else "LRN No"
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{field_label} '{lrn_value.strip()}' is already used on order {dup.order_no or dup.id}")

    if user.role != "vendor":
        _require_advance_for_oem_bill(db, order, data)

    for field, value in data.items():
        if field == "courier_id":
            value = _ensure_active_courier(db, value)
        previous = getattr(order, field, None)
        if previous != value:
            vendor_notify_fields[field] = {"from": previous, "to": value}
        setattr(order, field, value)

    rule_errors = order_rule_errors(order)
    if rule_errors:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Cannot save yet: " + "; ".join(rule_errors) + ".")

    if consignee_updates is not None:
        if user.role == "vendor" and not can_vendor_pending and not can_edit_order:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot edit consignee addresses")
        rows = _validate_consignee_rows(consignee_updates)
        _replace_consignee_addresses(db, order.id, rows)

    if item_updates is not None:
        existing_items = {
            item.id: item
            for item in db.scalars(select(OrderItem).where(OrderItem.order_id == order.id)).all()
        }
        validated_updates: list[OrderItemUpdate] = []
        for item_data in item_updates:
            item_payload = item_data if isinstance(item_data, OrderItemUpdate) else OrderItemUpdate.model_validate(item_data)
            item = existing_items.get(item_payload.id)
            if item is None:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Order item {item_payload.id} does not belong to this order")
            validated_updates.append(
                OrderItemUpdate(
                    id=item.id,
                    item_code=item_payload.item_code,
                    item_id=item_payload.item_id if item_payload.item_id is not None else item.item_id,
                    serial_no=item_payload.serial_no if item_payload.serial_no is not None else item.serial_no,
                    serial_no_2=item_payload.serial_no_2 if item_payload.serial_no_2 is not None else item.serial_no_2,
                    pcb_warranty_years=item_payload.pcb_warranty_years,
                    component_warranty_years=item_payload.component_warranty_years,
                    machine_warranty_years=item_payload.machine_warranty_years,
                    free_service_count=item_payload.free_service_count,
                    installation_status=item_payload.installation_status,
                )
            )

        _validate_order_item_serials(db, validated_updates, exclude_item_ids=set(existing_items.keys()))

        for item_payload in validated_updates:
            item = existing_items.get(item_payload.id)
            if item is None:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Order item {item_payload.id} does not belong to this order")
            previous_values = {
                "item_code": item.item_code,
                "item_id": item.item_id,
                "serial_no": item.serial_no,
                "serial_no_2": item.serial_no_2,
                "pcb_warranty_years": item.pcb_warranty_years,
                "component_warranty_years": item.component_warranty_years,
                "machine_warranty_years": item.machine_warranty_years,
                "free_service_count": item.free_service_count,
                "installation_status": item.installation_status,
            }

            item.item_code = item_payload.item_code.strip() if item_payload.item_code else None
            item.item_id = item_payload.item_id
            item.serial_no = item_payload.serial_no.strip() if item_payload.serial_no else None
            item.serial_no_2 = item_payload.serial_no_2.strip() if item_payload.serial_no_2 else None
            if item_payload.pcb_warranty_years is not None:
                item.pcb_warranty_years = item_payload.pcb_warranty_years
            if item_payload.component_warranty_years is not None:
                item.component_warranty_years = item_payload.component_warranty_years
            if item_payload.machine_warranty_years is not None:
                item.machine_warranty_years = item_payload.machine_warranty_years
            if item_payload.free_service_count is not None:
                item.free_service_count = item_payload.free_service_count
            if item_payload.installation_status is not None:
                item.installation_status = item_payload.installation_status

            latest_serial = item.serial_no or item.serial_no_2
            if latest_serial:
                changes: dict[str, dict[str, object | None]] = {}
                current_values = {
                    "item_code": item.item_code,
                    "item_id": item.item_id,
                    "serial_no": item.serial_no,
                    "serial_no_2": item.serial_no_2,
                    "pcb_warranty_years": item.pcb_warranty_years,
                    "component_warranty_years": item.component_warranty_years,
                    "machine_warranty_years": item.machine_warranty_years,
                    "free_service_count": item.free_service_count,
                    "installation_status": item.installation_status,
                }
                for field_name, current_value in current_values.items():
                    if previous_values[field_name] != current_value:
                        changes[field_name] = {
                            "from": previous_values[field_name],
                            "to": current_value,
                        }

                if changes or order_expected_delivery_before != order.expected_delivery_date:
                    metadata = {
                        "order_id": order.id,
                        "order_no": order.order_no,
                        "changes": changes,
                    }
                    if order_expected_delivery_before != order.expected_delivery_date:
                        metadata["expected_delivery_date"] = {
                            "from": order_expected_delivery_before.isoformat() if order_expected_delivery_before else None,
                            "to": order.expected_delivery_date.isoformat() if order.expected_delivery_date else None,
                        }
                    create_serial_history_event(
                        db,
                        serial_no=latest_serial,
                        serial_no_2=item.serial_no_2 if latest_serial == item.serial_no else item.serial_no,
                        order_item_id=item.id,
                        event_type=EVENT_TYPES["ORDER"],
                        event_subtype="ORDER_ITEM_UPDATED",
                        event_at=datetime.now(timezone.utc),
                        performed_by_user_id=user.id,
                        performed_by_name=user.name,
                        source_table="order_items",
                        source_id=item.id,
                        title="Order line item updated",
                        description="Warranty or serial details were updated from the order page.",
                        metadata=metadata,
                    )

    from app.services.pending_action_sync import sync_order_pending_actions

    sync_order_installation_policy(db, order)
    sync_order_pending_actions(db, order)
    if "oem_bill_amount" in data:
        _sync_oem_bill_ledger_entry(db, order)
    if "freight_amount" in data or "courier_id" in data:
        _sync_freight_ledger_entry(db, order)
    if "return_freight_amount" in data or "courier_id" in data:
        _sync_return_freight_ledger_entry(db, order)
    db.commit()
    db.refresh(order)
    if old_status != order.status and order.status == "Delivered":
        notify_customer_order_delivered(background_tasks, order)
    if order.vendor_id and vendor_notify_fields and user.role != "vendor":
        vendor = db.get(Vendor, order.vendor_id)
        if vendor is not None:
            notify_vendor_order_update(
                background_tasks,
                vendor=vendor,
                order=order,
                changed_fields=vendor_notify_fields,
                actor_label=user.name or user.role or "Indcool",
            )
    return _hydrate_order(db, order)


@router.delete("/{order_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_order(
    order_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    order = _load_order(db, user, order_id)
    if not can_act_on(db, user, "orders", "can_delete", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot delete orders")
    order.deleted_at = datetime.now(timezone.utc)
    db.commit()


# ---------------------------------------------------------------------------
# Bulk serial assignment endpoint
# ---------------------------------------------------------------------------

from pydantic import BaseModel

class BulkSerialSubmitRequest(BaseModel):
    order_id: int
    order_item_ids: list[int] = []  # validation cross-check only; grouping is driven by selected_serials
    selected_serials: list[str]  # ordered list of "{order_item_id}-serial1"/"serial2" identifiers


def _chunk_by_size(values: list, chunk_size: int) -> list[tuple]:
    """Group values into fixed-size chunks; chunk_size 1 = one serial per row, 2 = dual-serial units."""
    size = max(1, chunk_size)
    return [tuple(values[i:i + size]) for i in range(0, len(values), size)]


def _chunk_pairs(values: list) -> list[tuple]:
    """Group a list into consecutive pairs (dual-serial item codes)."""
    return _chunk_by_size(values, 2)


@router.post("/{order_id}/submit-serials", status_code=status.HTTP_200_OK)
def submit_serials_for_assignment(
    order_id: int,
    body: BulkSerialSubmitRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """
    Vendor submits selected serial numbers (which may span multiple OrderItem rows) for
    engineer assignment. For item codes with one serial per unit, each selected serial
    becomes its own locked row. For dual-serial item codes (e.g. Split AC), selected
    serials are paired two at a time in selection order into locked rows.
    Any leftover (non-selected) serials on the touched original rows are likewise re-paired
    into brand-new OPEN ("Not Requested") rows, and the original rows are deleted. Selecting a
    serial that already belongs to a locked row is a no-op for that serial (reported as
    skipped) rather than failing the whole batch.
    """
    from app.models.installation import InstallationRequest

    order = _load_order(db, user, order_id)
    if not _can_submit_serials(db, user, order):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot edit this order")

    require_order_installation(order)
    if order.status != "Delivered":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Can only submit serials from Delivered orders",
        )
    if not (order.oem_bill_no or "").strip():
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "OEM Bill No is required before submitting installation requests",
        )

    if not body.selected_serials:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No serials selected")

    # Parse "{order_item_id}-serial1"/"serial2" identifiers, preserving selection order.
    parsed: list[tuple[int, str]] = []
    for key in body.selected_serials:
        try:
            item_id_str, slot = key.rsplit("-", 1)
            item_id = int(item_id_str)
        except ValueError:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Invalid serial selection: {key}")
        if slot not in ("serial1", "serial2"):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Invalid serial selection: {key}")
        parsed.append((item_id, slot))

    referenced_ids = {item_id for item_id, _ in parsed}
    items_by_id = {
        item.id: item
        for item in db.scalars(
            select(OrderItem).where(
                OrderItem.id.in_(referenced_ids),
                OrderItem.order_id == order_id,
            )
        ).all()
    }
    if len(items_by_id) != len(referenced_ids):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Some order items do not belong to this order",
        )

    selected_item_codes = {
        (item.item_code or "").strip() or "UNASSIGNED"
        for item in items_by_id.values()
    }
    if len(selected_item_codes) > 1:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Installation request submission can include serials from only one item code at a time",
        )

    reference_item = next(iter(items_by_id.values()))
    serial_count = _resolve_serial_count(db, reference_item.item_id, reference_item.item_code)
    chunk_size = 2 if serial_count >= 2 else 1

    # Resolve to (item, slot, serial_value) in selection order, skipping already-locked rows.
    resolved: list[tuple[OrderItem, str, str]] = []
    skipped_already_submitted: list[str] = []
    for item_id, slot in parsed:
        item = items_by_id[item_id]
        if item.installation_status != "Not Requested":
            skipped_already_submitted.append(getattr(item, "serial_no" if slot == "serial1" else "serial_no_2") or f"item#{item_id}:{slot}")
            continue
        serial_value = item.serial_no if slot == "serial1" else item.serial_no_2
        if not serial_value:
            continue  # nothing selected in that slot; ignore silently
        resolved.append((item, slot, serial_value))

    if not resolved:
        return {
            "message": "No new serials submitted",
            "count": 0,
            "order_id": order_id,
            "order_no": order.order_no,
            "submitted_order_item_ids": [],
            "repaired_open_order_item_ids": [],
            "consumed_order_item_ids": [],
            "skipped_already_submitted": skipped_already_submitted,
        }

    def consignee_chunks(values):
        # Never combine serials for two delivery locations into a single new row.
        grouped = {}
        for value in values:
            grouped.setdefault(value[0].consignee_address_id, []).append(value)
        for group in grouped.values():
            yield from _chunk_by_size(group, chunk_size)

    if serial_count >= 2:
        selected_chunks = list(consignee_chunks(resolved))
        incomplete_pair = any(len(chunk) != chunk_size for chunk in selected_chunks)
        mismatched_pair = any(
            {slot for _, slot, _ in chunk} != {"serial1", "serial2"}
            for chunk in selected_chunks
            if len(chunk) == chunk_size
        )
        if incomplete_pair or mismatched_pair:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Select one Serial 1 and one Serial 2 for each installation unit with the same consignee",
            )

    global_conflicts = _find_global_serial_conflicts(
        db,
        {serial_value for _, _, serial_value in resolved},
        exclude_item_ids=referenced_ids,
    )
    if global_conflicts:
        serial_value = next(
            value for _, _, value in resolved
            if _normalize_serial(value) in global_conflicts
        )
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Serial '{serial_value}' already exists in another order and cannot be submitted",
        )

    touched_items = {item.id: item for item, _, _ in resolved}
    selected_keys = {(item.id, slot) for item, slot, _ in resolved}

    # Leftover serials: the non-selected slot(s) on any touched row, in row-encounter order.
    leftover: list[tuple[OrderItem, str, str]] = []
    for item in touched_items.values():
        selected_serial_values = {
            _normalize_serial(item.serial_no if slot == "serial1" else item.serial_no_2)
            for slot in ("serial1", "serial2")
            if (item.id, slot) in selected_keys
        }
        for slot in ("serial1", "serial2"):
            if slot == "serial2" and serial_count < 2:
                continue
            if (item.id, slot) in selected_keys:
                continue
            serial_value = item.serial_no if slot == "serial1" else item.serial_no_2
            if not serial_value:
                continue
            # Same serial copied into both columns is one physical unit; do not spawn a second open row.
            if _normalize_serial(serial_value) in selected_serial_values:
                continue
            leftover.append((item, slot, serial_value))

    archived_item_ids = set(db.scalars(select(InstallationRequest.order_item_id).where(InstallationRequest.order_item_id.in_(list(touched_items)), InstallationRequest.status == "Return Approved - Closed")).all())
    reused_ids = set()

    def _make_row(chunk: list[tuple[OrderItem, str, str]], locked: bool) -> OrderItem:
        source_item = chunk[0][0]
        if any(item.id in archived_item_ids for item, _, _ in chunk):
            actual = {(item.id, slot) for item, slot, _ in chunk}
            expected = {(source_item.id, slot) for slot, value in (("serial1", source_item.serial_no), ("serial2", source_item.serial_no_2)) if value}
            if actual != expected or not locked:
                raise HTTPException(409, "Select the original returned serial pair together; its audit row cannot be split or rearranged")
            source_item.installation_status = "Submitted"
            reused_ids.add(source_item.id)
            db.add(InstallationRequest(source="vendor", customer_name=order.customer_name or "Unknown", contact_number=order.customer_contact or "", customer_email=order.customer_email, address=order.customer_address or order.customer_city or "", order_id=order.id, order_item_id=source_item.id, product_name=_resolve_item_name(db, source_item.item_id), serial_no=source_item.serial_no, serial_no_2=source_item.serial_no_2, request_date=datetime.now(timezone.utc), status="Submitted"))
            return source_item
        # Preserve each serial's original slot (serial1 -> serial_no, serial2 -> serial_no_2)
        # rather than assigning by chunk position, so a "Serial 2" origin never lands in the
        # new row's "Serial 1" column.
        serial1_val = next((val for _, slot, val in chunk if slot == "serial1"), None)
        serial2_val = next((val for _, slot, val in chunk if slot == "serial2"), None)
        # If both selected serials came from the same original slot (e.g. two serial1's),
        # there's no slot collision to worry about -- just place them in order.
        if serial1_val is not None and serial2_val is not None:
            new_serial_no, new_serial_no_2 = serial1_val, serial2_val
        else:
            values = [val for _, _, val in chunk]
            new_serial_no = values[0]
            new_serial_no_2 = values[1] if len(values) > 1 and serial_count >= 2 else None

        new_item = OrderItem(
            consignee_address_id=source_item.consignee_address_id,
            order_id=order_id,
            item_id=source_item.item_id,
            item_code=source_item.item_code,
            serial_no=new_serial_no,
            serial_no_2=new_serial_no_2,
            item_qty=source_item.item_qty,
            pcb_warranty_years=source_item.pcb_warranty_years,
            component_warranty_years=source_item.component_warranty_years,
            machine_warranty_years=source_item.machine_warranty_years,
            free_service_count=source_item.free_service_count,
            dry_free_service_count=source_item.dry_free_service_count,
            wet_free_service_count=source_item.wet_free_service_count,
            service_consume_count=source_item.service_consume_count,
            installation_status="Submitted" if locked else "Not Requested",
        )
        db.add(new_item)
        db.flush()  # obtain new_item.id
        if locked:
            db.add(InstallationRequest(
                source="vendor",
                customer_name=order.customer_name or "Unknown",
                contact_number=order.customer_contact or "",
                address=order.customer_city or "",
                order_id=order.id,
                order_item_id=new_item.id,
                product_name=_resolve_item_name(db, new_item.item_id),
                serial_no=new_item.serial_no,
                serial_no_2=new_item.serial_no_2,
                request_date=datetime.now(timezone.utc),
                assigned_engineer=None,
                status="Submitted",
            ))
        return new_item

    submitted_ids: list[int] = []
    for chunk_values in consignee_chunks(resolved):
        new_item = _make_row(list(chunk_values), locked=True)
        submitted_ids.append(new_item.id)

    repaired_ids: list[int] = []
    for chunk_values in consignee_chunks(leftover):
        new_item = _make_row(list(chunk_values), locked=False)
        repaired_ids.append(new_item.id)

    consumed_ids = [item_id for item_id in touched_items if item_id not in reused_ids]
    blocking_claim = db.scalar(
        select(Claim.id).where(Claim.order_item_id.in_(consumed_ids)).limit(1)
    )
    if blocking_claim is not None:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "One or more selected serial rows are already linked to a claim and cannot be rearranged",
        )

    blocking_complaint = db.scalar(
        select(func.count()).select_from(Complaint).where(Complaint.order_item_id.in_(consumed_ids))
    )
    if blocking_complaint:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "One or more selected serial rows are already linked to a complaint and cannot be rearranged",
        )

    # Historical serial events should remain, but they must be detached from the soon-to-be
    # deleted source rows because serial_history_events.order_item_id is a foreign key.
    db.query(SerialHistoryEvent).filter(
        SerialHistoryEvent.order_item_id.in_(consumed_ids)
    ).update(
        {SerialHistoryEvent.order_item_id: None},
        synchronize_session=False,
    )

    for item in touched_items.values():
        if item.id not in reused_ids:
            db.delete(item)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Selected serial rows are still referenced elsewhere and could not be submitted. Please refresh the order and try again.",
        )

    return {
        "message": f"Submitted {len(submitted_ids)} row(s) for engineer assignment",
        "count": len(submitted_ids),
        "order_id": order_id,
        "order_no": order.order_no,
        "submitted_order_item_ids": submitted_ids,
        "repaired_open_order_item_ids": repaired_ids,
        "consumed_order_item_ids": consumed_ids,
        "skipped_already_submitted": skipped_already_submitted,
    }
