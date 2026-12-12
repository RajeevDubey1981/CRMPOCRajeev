from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.partner_integration import PartnerToken
from app.partner_auth import require_partner, require_serial_key
from app.schemas.partner_serials import BulkOrderInput, OemSerialInput, OrderInput, PartnerAbility, SerialInput
from app.services import partner_serials as service
from app.services.partner_serials import Result


router = APIRouter(prefix="/api", tags=["partner serials"])


def _request_docs(model: type[BaseModel], example: dict, *, serial_key: bool = False) -> dict:
    docs = {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": model.model_json_schema(), "example": example}},
        },
    }
    if serial_key:
        docs["parameters"] = [{
            "name": "X-Access-Key",
            "in": "header",
            "required": True,
            "description": "The configured Serial Validation access key.",
            "schema": {"type": "string"},
        }]
    return docs


OEM_REQUEST = _request_docs(OemSerialInput, {"MaterialCode": "PROD-001", "SerialNo": "000123", "DealerCode": "DLR001"})


async def _payload(request: Request) -> object:
    # Parse after authentication so malformed JSON cannot bypass the auth response.
    try:
        return await request.json()
    except ValueError:
        return None


def _serial_response(result: Result, data: dict | None = None, *, direct: bool = False) -> dict:
    response = {"success": result.code == 0, "responseStatus": result.code, "message": result.message}
    if direct:
        response.update(ResponseStatus=result.code, ResponseMessage=result.message)
    if data is not None:
        response["data"] = data
    return response


def _oem_response(result: Result) -> dict:
    return {"ResponseStatus": result.code, "ResponseMessage": result.message}


@router.post(
    "/serial-numbers/validate",
    openapi_extra=_request_docs(
        SerialInput, {"materialCode": "PROD-001", "serialNumber": "000123", "dealerCode": "DLR001"}, serial_key=True,
    ),
)
def validate_serial(
    token: PartnerToken = Depends(require_partner(PartnerAbility.SERIAL_VALIDATE)),
    _: None = Depends(require_serial_key),
    payload: object = Depends(_payload),
    db: Session = Depends(get_db),
):
    try:
        data = SerialInput.model_validate(payload)
    except ValidationError:
        return _serial_response(Result.MISSING, direct=True)
    result, details = service.validate_direct(db, data, token)
    return _serial_response(result, details, direct=True)


@router.post(
    "/serial-numbers/validate-by-order",
    openapi_extra=_request_docs(OrderInput, {"orderId": 42, "itemId": 7}, serial_key=True),
)
def validate_by_order(
    token: PartnerToken = Depends(require_partner(PartnerAbility.SERIAL_ORDER)),
    _: None = Depends(require_serial_key),
    payload: object = Depends(_payload),
    db: Session = Depends(get_db),
):
    try:
        data = OrderInput.model_validate(payload)
    except ValidationError:
        return _serial_response(Result.MISSING)
    result, order, dealer = service.find_order(db, data.order_id, token)
    if order is None:
        return _serial_response(result)
    items = service.order_items(db, order.id, None if data.item_id is None else [data.item_id])
    details = {"orderId": order.id, "orderNo": order.order_no, "dealerCode": dealer.vendor_code}
    if not items:
        return _serial_response(Result.ITEM, {**details, "itemId": data.item_id})
    result, item = next(iter(service.order_item_results(db, items).values()))
    return _serial_response(result, {**details, **item})


@router.post(
    "/serial-numbers/validate-bulk",
    openapi_extra=_request_docs(BulkOrderInput, {"orderId": 42, "items": [{"itemId": 7}, {"itemId": 8}]}, serial_key=True),
)
def validate_bulk(
    token: PartnerToken = Depends(require_partner(PartnerAbility.SERIAL_BULK)),
    _: None = Depends(require_serial_key),
    payload: object = Depends(_payload),
    db: Session = Depends(get_db),
):
    try:
        data = BulkOrderInput.model_validate(payload)
    except ValidationError:
        return _serial_response(Result.MISSING)
    result, order, dealer = service.find_order(db, data.order_id, token)
    if order is None:
        return _serial_response(result)
    requested_ids = [item.item_id for item in data.items]
    unique_ids = list(dict.fromkeys(requested_ids))
    outcomes = {}
    # Keep individual statements within the database bind parameter limits.
    for start in range(0, len(unique_ids), 500):
        items = service.order_items(db, order.id, unique_ids[start:start + 500])
        outcomes.update(service.order_item_results(db, items))
    results = []
    for item_id in requested_ids:
        result, details = outcomes.get(item_id, (Result.ITEM, {"itemId": item_id}))
        results.append({"itemId": item_id, **_serial_response(result, details)})
    valid = sum(entry["success"] for entry in results)
    return {
        **_serial_response(Result.BATCH_VALIDATED, {"orderId": order.id, "orderNo": order.order_no, "dealerCode": dealer.vendor_code}),
        "results": results,
        "summary": {"total": len(results), "valid": valid, "invalid": len(results) - valid},
    }


def _oem_operation(db: Session, token: PartnerToken, payload: object, *, block: bool | None) -> dict:
    try:
        data = OemSerialInput.model_validate(payload)
    except ValidationError:
        return _oem_response(Result.MISSING)
    if block is None:
        result, _ = service.validate_direct(db, data, token)
    else:
        result = service.set_block_state(db, data, token, block=block)
    return _oem_response(result)


@router.post("/oem/validate-serial", openapi_extra=OEM_REQUEST)
def oem_validate(
    token: PartnerToken = Depends(require_partner(PartnerAbility.OEM_VALIDATE)),
    payload: object = Depends(_payload),
    db: Session = Depends(get_db),
):
    return _oem_operation(db, token, payload, block=None)


@router.post("/oem/block-serial", openapi_extra=OEM_REQUEST)
def oem_block(
    token: PartnerToken = Depends(require_partner(PartnerAbility.OEM_BLOCK)),
    payload: object = Depends(_payload),
    db: Session = Depends(get_db),
):
    return _oem_operation(db, token, payload, block=True)


@router.post("/oem/unblock-serial", openapi_extra=OEM_REQUEST)
def oem_unblock(
    token: PartnerToken = Depends(require_partner(PartnerAbility.OEM_UNBLOCK)),
    payload: object = Depends(_payload),
    db: Session = Depends(get_db),
):
    return _oem_operation(db, token, payload, block=False)


@router.get("/oem/health")
def health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return {"status": "ok"}


# The identifiers in partner JSON are compared to catalog and serial records verbatim
# after trimming. They are passed as bound parameters and never rendered as HTML.
PARTNER_SERIAL_POST_PATHS = frozenset(route.path for route in router.routes if "POST" in route.methods)
