import hashlib
import logging
import re
import secrets
from datetime import datetime, timezone

from fastapi import Depends, Header, HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.deps import CREDENTIALS_EXC, get_current_user
from app.models.partner_integration import PartnerIntegration, PartnerIntegrationDealer, PartnerToken
from app.models.user import User
from app.schemas.partner_serials import PartnerAbility
from app.services.role_access import is_system_admin


logger = logging.getLogger("uvicorn.error").getChild("partner_api")
partner_bearer = HTTPBearer(
    scheme_name="PartnerBearer",
    description="Use the token issued by the partner integration token endpoint.",
    auto_error=False,
)
admin_bearer = HTTPBearer(
    scheme_name="CrmAdminBearer",
    description="Use the access_token returned by POST /api/auth/login for a CRM system administrator.",
    auto_error=False,
)
TOKEN_PATTERN = re.compile(r"idcstf_[A-Za-z0-9_-]{43}")


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_partner_token() -> str:
    return f"idcstf_{secrets.token_urlsafe(32)}"


def require_partner_admin(
    credentials: HTTPAuthorizationCredentials | None = Security(admin_bearer),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None:
        raise CREDENTIALS_EXC
    user = get_current_user(token=credentials.credentials, db=db)
    if not is_system_admin(user):
        raise HTTPException(403, "Insufficient permissions")
    return user


def require_partner(ability: PartnerAbility):
    def authenticate(
        credentials: HTTPAuthorizationCredentials | None = Security(partner_bearer),
        db: Session = Depends(get_db),
    ) -> PartnerToken:
        token = None
        if credentials and TOKEN_PATTERN.fullmatch(credentials.credentials):
            token = db.scalar(
                select(PartnerToken)
                .join(PartnerIntegration)
                .where(
                    PartnerToken.secret_hash == token_digest(credentials.credentials),
                    PartnerToken.revoked_at.is_(None),
                    PartnerToken.expires_at > datetime.now(timezone.utc),
                    PartnerIntegration.is_active.is_(True),
                )
            )
        if token is None:
            raise HTTPException(401, "Invalid partner credentials", headers={"WWW-Authenticate": "Bearer"})
        if ability.value not in token.abilities:
            raise HTTPException(403, "Partner token lacks the required ability")
        logger.info("Partner API authenticated integration_id=%s token_id=%s ability=%s", token.integration_id, token.id, ability.value)
        return token

    return authenticate


def require_serial_key(access_key: str | None = Header(None, alias="X-Access-Key", include_in_schema=False)) -> None:
    expected = settings.partner_serial_access_key.get_secret_value()
    if not expected or not access_key or not secrets.compare_digest(token_digest(access_key), token_digest(expected)):
        raise HTTPException(401, "Invalid serial access key")


def require_dealer(db: Session, token: PartnerToken, vendor_id: int) -> None:
    if db.get(PartnerIntegrationDealer, (token.integration_id, vendor_id)) is None:
        raise HTTPException(403, "Dealer is outside the integration scope")
