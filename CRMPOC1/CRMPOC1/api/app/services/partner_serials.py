from datetime import datetime, timezone
from enum import Enum

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.models.item_master import ItemMaster
from app.models.order import Order, OrderItem
from app.models.partner_integration import OemDealerMapping, PartnerToken
from app.models.vendor import Vendor
from app.partner_auth import require_dealer
from app.schemas.partner_serials import SerialInput


class Result(Enum):
    VALID = 0, "Serial is valid"
    BLOCKED_NOW = 0, "Serial blocked"
    UNBLOCKED = 0, "Serial is available"
    BATCH_VALIDATED = 0, "Batch validated"
    BLOCKED = -1, "Serial is already blocked"
    MATERIAL = -2, "Invalid material code"
    SERIAL = -3, "Invalid serial number"
    AMBIGUOUS = -3, "Serial matches multiple order items"
    ORDER = -3, "Order not found"
    ITEM = -3, "Item not found on this order"
    MODEL = -4, "Serial does not match the material code"
    DEALER = -5, "Invalid or ambiguous dealer code"
    OWNER = -5, "Serial was billed to another dealer"
    MISSING = -6, "Required fields are missing or invalid"

    @property
    def code(self) -> int:
        return self.value[0]

    @property
    def message(self) -> str:
        return self.value[1]


AVAILABLE = "available"
BLOCKED = "blocked"


def _normalized(column):
    return func.lower(func.trim(column))


def dealer_candidates(db: Session, code: str) -> list[Vendor]:
    return list(
        db.scalars(
            select(Vendor)
            .outerjoin(OemDealerMapping, OemDealerMapping.vendor_id == Vendor.id)
            .where(
                Vendor.deleted_at.is_(None),
                Vendor.is_active.is_(True),
                or_(_normalized(Vendor.vendor_code) == code.lower(), OemDealerMapping.code == code.lower()),
            )
            .limit(2)
        )
    )


def _material(db: Session, code: str) -> ItemMaster | None:
    matches = db.scalars(
        select(ItemMaster)
        .where(
            ItemMaster.deleted_at.is_(None),
            ItemMaster.is_active.is_(True),
            _normalized(ItemMaster.item_code) == code.lower(),
        )
        .limit(2)
    ).all()
    return matches[0] if len(matches) == 1 else None


def _serial_matches(serial: str):
    return or_(
        _normalized(OrderItem.serial_no) == serial.lower(),
        _normalized(OrderItem.serial_no_2) == serial.lower(),
    )


def _item_matches_material(material: ItemMaster):
    return or_(
        OrderItem.item_id == material.id,
        and_(OrderItem.item_id.is_(None), _normalized(OrderItem.item_code) == material.item_code.strip().lower()),
    )


def _find_serial(
    db: Session, data: SerialInput, token: PartnerToken
) -> tuple[Result, OrderItem | None, Vendor | None, ItemMaster | None]:
    dealers = dealer_candidates(db, data.dealer_code)
    if len(dealers) != 1:
        return Result.DEALER, None, None, None
    dealer = dealers[0]
    require_dealer(db, token, dealer.id)

    material = _material(db, data.material_code)
    if material is None:
        return Result.MATERIAL, None, None, None

    serial_lookup = (
        select(OrderItem, Order.vendor_id)
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.deleted_at.is_(None), _serial_matches(data.serial_number))
    )
    matches = db.execute(serial_lookup.where(_item_matches_material(material)).limit(2)).all()
    if not matches:
        serial_exists = db.scalar(serial_lookup.with_only_columns(OrderItem.id).limit(1)) is not None
        return (Result.MODEL if serial_exists else Result.SERIAL), None, None, None
    if len(matches) > 1:
        return Result.AMBIGUOUS, None, None, None
    item, vendor_id = matches[0]
    if vendor_id != dealer.id:
        return Result.OWNER, None, None, None
    return Result.VALID, item, dealer, material


def validate_direct(db: Session, data: SerialInput, token: PartnerToken) -> tuple[Result, dict | None]:
    result, item, dealer, material = _find_serial(db, data, token)
    if item is None:
        return result, None
    if item.stock_status == BLOCKED:
        return Result.BLOCKED, None
    return Result.VALID, {
        "materialCode": material.item_code,
        "serialNumber": data.serial_number,
        "dealerCode": dealer.vendor_code,
    }


def find_order(db: Session, reference: int | str, token: PartnerToken) -> tuple[Result, Order | None, Vendor | None]:
    identity = Order.id == reference if isinstance(reference, int) else Order.order_no == reference
    order = db.scalar(select(Order).where(identity, Order.deleted_at.is_(None)))
    if order is None:
        return Result.ORDER, None, None
    dealer = db.get(Vendor, order.vendor_id) if order.vendor_id is not None else None
    if dealer is None or not dealer.is_active or dealer.deleted_at is not None:
        return Result.DEALER, None, None
    require_dealer(db, token, dealer.id)
    return Result.VALID, order, dealer


def order_items(db: Session, order_id: int, item_ids: list[int] | None) -> dict[int, OrderItem]:
    query = select(OrderItem).where(OrderItem.order_id == order_id)
    if item_ids is None:
        query = query.order_by(OrderItem.id).limit(1)
    else:
        query = query.where(OrderItem.id.in_(set(item_ids)))
    return {item.id: item for item in db.scalars(query)}


def order_item_results(db: Session, items: dict[int, OrderItem]) -> dict[int, tuple[Result, dict]]:
    by_id = {item.item_id for item in items.values() if item.item_id is not None}
    by_code = {(item.item_code or "").strip().lower() for item in items.values() if item.item_id is None} - {""}
    if not items:
        return {}
    catalog = db.scalars(
        select(ItemMaster).where(
            ItemMaster.deleted_at.is_(None),
            ItemMaster.is_active.is_(True),
            or_(ItemMaster.id.in_(by_id), _normalized(ItemMaster.item_code).in_(by_code)),
        )
    ).all()
    catalog_ids = {material.id: material for material in catalog}
    catalog_codes = {}
    for material in catalog:
        code = material.item_code.strip().lower()
        # A duplicated code cannot identify a legacy line with no catalog ID.
        catalog_codes[code] = None if code in catalog_codes else material

    results = {}
    for item in items.values():
        material = (
            catalog_ids.get(item.item_id) if item.item_id is not None
            else catalog_codes.get((item.item_code or "").strip().lower())
        )
        serial = (item.serial_no or "").strip() or (item.serial_no_2 or "").strip()
        data = {"itemId": item.id, "materialCode": material.item_code if material else None, "serialNumber": serial or None}
        if material is None:
            result = Result.MATERIAL
        elif not serial:
            result = Result.SERIAL
        elif item.stock_status == BLOCKED:
            result = Result.BLOCKED
        else:
            result = Result.VALID
        results[item.id] = result, data
    return results


def set_block_state(db: Session, data: SerialInput, token: PartnerToken, *, block: bool) -> Result:
    result, item, dealer, material = _find_serial(db, data, token)
    if item is None:
        return result
    expected, target = (AVAILABLE, BLOCKED) if block else (BLOCKED, AVAILABLE)
    if item.stock_status == target:
        return Result.BLOCKED if block else Result.UNBLOCKED

    now = datetime.now(timezone.utc)
    changes = (
        {"blocked_at": now, "blocked_by_dealer_code": data.dealer_code}
        if block else {"blocked_at": None, "blocked_by_dealer_code": None, "unblocked_at": now}
    )
    # Recheck the stock state and the serial's ownership in the write itself.
    owned_order = (
        select(Order.id)
        .join(Vendor, Order.vendor_id == Vendor.id)
        .where(
            Order.id == OrderItem.order_id,
            Order.vendor_id == dealer.id,
            Order.deleted_at.is_(None),
            Vendor.deleted_at.is_(None),
            Vendor.is_active.is_(True),
        )
        .exists()
    )
    changed = db.execute(
        update(OrderItem)
        .where(
            OrderItem.id == item.id,
            OrderItem.stock_status == expected,
            _serial_matches(data.serial_number),
            _item_matches_material(material),
            owned_order,
        )
        .values(stock_status=target, **changes)
        .execution_options(synchronize_session=False)
    )
    if changed.rowcount == 1:
        db.commit()
        return Result.BLOCKED_NOW if block else Result.UNBLOCKED

    db.rollback()
    result, item, _, _ = _find_serial(db, data, token)
    if item is None:
        return result
    if item.stock_status == target:
        return Result.BLOCKED if block else Result.UNBLOCKED
    raise HTTPException(409, "Serial changed during the request")
