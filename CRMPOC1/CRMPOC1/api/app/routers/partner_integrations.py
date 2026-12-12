from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.partner_integration import OemDealerMapping, PartnerIntegration, PartnerIntegrationDealer, PartnerToken
from app.models.user import User
from app.models.vendor import Vendor
from app.partner_auth import new_partner_token, require_partner_admin, token_digest
from app.schemas.partner_serials import IntegrationCreate, IntegrationOut, IssuedToken, OemDealerCodeInput, TokenCreate, TokenOut
from app.services.partner_serials import dealer_candidates


router = APIRouter(
    prefix="/api/admin/partner-integrations",
    tags=["partner integration administration"],
    dependencies=[Depends(require_partner_admin)],
)


def _get_integration(db: Session, integration_id: int) -> PartnerIntegration:
    integration = db.get(PartnerIntegration, integration_id)
    if integration is None:
        raise HTTPException(404, "Integration not found")
    return integration


@router.get("", response_model=list[IntegrationOut])
def list_integrations(db: Session = Depends(get_db)):
    rows = db.execute(
        select(PartnerIntegration, PartnerIntegrationDealer.vendor_id)
        .outerjoin(PartnerIntegrationDealer)
        .order_by(PartnerIntegration.id, PartnerIntegrationDealer.vendor_id)
    )
    integrations = {}
    for row, vendor_id in rows:
        if row.id not in integrations:
            integrations[row.id] = IntegrationOut(id=row.id, name=row.name, is_active=row.is_active, vendor_ids=[])
        if vendor_id is not None:
            integrations[row.id].vendor_ids.append(vendor_id)
    return list(integrations.values())


@router.post("", response_model=IntegrationOut, status_code=201)
def create_integration(body: IntegrationCreate, db: Session = Depends(get_db)):
    vendors = set(db.scalars(
        select(Vendor.id).where(Vendor.id.in_(body.vendor_ids), Vendor.deleted_at.is_(None), Vendor.is_active.is_(True))
    ))
    if vendors != body.vendor_ids:
        raise HTTPException(422, "Select active dealers for the integration")
    integration = PartnerIntegration(name=body.name)
    db.add(integration)
    try:
        db.flush()
        db.add_all(PartnerIntegrationDealer(integration_id=integration.id, vendor_id=vendor_id) for vendor_id in vendors)
        result = IntegrationOut(id=integration.id, name=integration.name, is_active=True, vendor_ids=sorted(vendors))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Could not create integration with this name and dealer scope") from None
    return result


@router.delete("/{integration_id}", status_code=204)
def disable_integration(integration_id: int, db: Session = Depends(get_db)) -> Response:
    integration = _get_integration(db, integration_id)
    integration.is_active = False
    db.execute(
        update(PartnerToken)
        .where(PartnerToken.integration_id == integration.id, PartnerToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc))
    )
    db.commit()
    return Response(status_code=204)


@router.get("/{integration_id}/tokens", response_model=list[TokenOut])
def list_tokens(integration_id: int, db: Session = Depends(get_db)):
    _get_integration(db, integration_id)
    return list(db.scalars(select(PartnerToken).where(PartnerToken.integration_id == integration_id).order_by(PartnerToken.id)))


@router.post("/{integration_id}/tokens", response_model=IssuedToken, status_code=201)
def issue_token(
    integration_id: int,
    body: TokenCreate,
    response: Response,
    admin: User = Depends(require_partner_admin),
    db: Session = Depends(get_db),
):
    integration = _get_integration(db, integration_id)
    if not integration.is_active:
        raise HTTPException(409, "Integration is disabled")
    plaintext = new_partner_token()
    token = PartnerToken(
        integration_id=integration.id,
        secret_hash=token_digest(plaintext),
        abilities=sorted(ability.value for ability in body.abilities),
        issued_by_user_id=admin.id,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=body.expires_in_hours),
    )
    db.add(token)
    db.flush()
    result = IssuedToken(token=plaintext, **TokenOut.model_validate(token).model_dump())
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    return result


@router.delete("/{integration_id}/tokens/{token_id}", status_code=204)
def revoke_token(integration_id: int, token_id: int, db: Session = Depends(get_db)) -> Response:
    token = db.scalar(select(PartnerToken).where(PartnerToken.integration_id == integration_id, PartnerToken.id == token_id))
    if token is None:
        raise HTTPException(404, "Token not found")
    db.execute(
        update(PartnerToken).where(PartnerToken.id == token.id, PartnerToken.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc))
    )
    db.commit()
    return Response(status_code=204)


@router.put("/dealers/{vendor_id}/oem-code", response_model=OemDealerCodeInput)
def set_oem_dealer_code(vendor_id: int, body: OemDealerCodeInput, db: Session = Depends(get_db)):
    vendor = db.get(Vendor, vendor_id)
    if vendor is None or not vendor.is_active or vendor.deleted_at is not None:
        raise HTTPException(404, "Active dealer not found")
    code = body.code.lower()
    if any(candidate.id != vendor.id for candidate in dealer_candidates(db, code)):
        raise HTTPException(409, "OEM code is already used by another dealer")
    mapping = db.scalar(select(OemDealerMapping).where(OemDealerMapping.vendor_id == vendor.id))
    if mapping is None:
        db.add(OemDealerMapping(code=code, vendor_id=vendor.id))
    else:
        mapping.code = code
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "OEM code conflicts with an existing dealer mapping") from None
    return OemDealerCodeInput(code=code)
