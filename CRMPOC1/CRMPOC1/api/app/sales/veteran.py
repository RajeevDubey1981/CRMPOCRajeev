"""INDcool Veteran Udyam Programme: applications for an Army Appliance Store.

A public, no-login form posts here. Each board or association gets its own link code (SalesCampaignLink), so the
source and district are decided on the server and never taken from the address. An application is a Sales lead of
its own (campaign "veteran_udyam"), with a reference like VU-0001. It grants nothing: the requested type only says
what the person is asking for.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.sales import army_messages, leads as L, secrets_box
from app.sales.access import Ctx, get_ctx, require
from app.sales.db import get_sales_db
from app.config import settings
from app.sales.models import SalesArmyMessage, SalesArmyPayment, SalesCampaignLink, SalesLead, SalesOtp

CAMPAIGN = "veteran_udyam"
CAMPAIGN_NAME = "INDcool Veteran Udyam Programme"
CONSENT_VERSION = "2026-11-v1"
STAGES = {
    "new": "New application", "screening": "Contacted / Screening", "briefing": "Briefing / Site review",
    "approval": "Approval pending", "approved": "Approved", "agreement": "Agreement", "payment": "Payment / Stock",
    "live": "Outlet live", "hold": "On hold", "withdrawn": "Withdrawn", "rejected": "Rejected",
}
CATEGORIES = (
    "Ex-serviceman (Army / Navy / Air Force)", "Serving personnel (Army / Navy / Air Force)", "Police (serving or retired)",
    "BSF / CRPF / CISF / ITBP / SSB / Assam Rifles", "Other paramilitary force", "Family of a serviceman", "Other (manual review)",
)
PREMISES = ("Yes, owned", "Yes, rented", "Not yet")
INVESTMENT = ("Rs 0 to 10 lakh", "Rs 10 to 20 lakh", "Rs 20 to 50 lakh", "Rs 50 lakh to 1 crore", "Rs 1 crore to 5 crore")
ID_TYPES = (
    "Aadhaar number", "Service / Discharge book number", "Ex-Servicemen Identity Card (ESM card)",
    "Police / force ID number", "PAN", "Voter ID", "Driving licence",
)

get_ctx_dep = get_ctx

public = APIRouter(prefix="/api/public/veteran-udyam", tags=["public"])
admin = APIRouter(prefix="/api/sales/veteran", tags=["sales"])

# A simple per-address limit on the public form: at most 8 submissions an hour from one address.
_HITS: dict[str, deque] = defaultdict(deque)
_LIMIT, _WINDOW = 8, 3600


def _too_many(ip: str) -> bool:
    now = time.time()
    q = _HITS[ip]
    while q and now - q[0] > _WINDOW:
        q.popleft()
    if len(q) >= _LIMIT:
        return True
    q.append(now)
    return False


def next_business_day(today: date | None = None) -> date:
    d = (today or date.today()) + timedelta(days=1)
    while d.weekday() >= 5:  # Saturday, Sunday
        d += timedelta(days=1)
    return d


def _link(sdb: Session, code: str) -> SalesCampaignLink:
    row = sdb.scalar(select(SalesCampaignLink).where(SalesCampaignLink.code == code, SalesCampaignLink.campaign == CAMPAIGN))
    if row is None or not row.is_active:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This link is not valid.")
    return row


def _wa_url(text: str) -> str | None:
    digits = re.sub(r"\D", "", settings.army_whatsapp_number or "")
    if not digits:
        return None
    from urllib.parse import quote

    return f"https://wa.me/{digits}?text={quote(text)}"


@public.get("/options")
def options():
    return {
        "campaign": CAMPAIGN_NAME, "categories": CATEGORIES, "premises": PREMISES, "investment": INVESTMENT, "id_types": ID_TYPES,
        "consent_version": CONSENT_VERSION, "whatsapp_url": _wa_url("I want to apply for the INDcool Veteran Udyam Programme (Army Appliance Store)."),
    }


@public.get("/{code}")
def link_info(code: str, sdb: Session = Depends(get_sales_db)):
    row = _link(sdb, code)
    return {"campaign": CAMPAIGN_NAME, "label": row.label, "state": row.state, "district": row.district}


# ---------------- mobile OTP: the form is accepted only for a mobile that proved it can receive the code ----------------
OTP_TTL_MIN, OTP_MAX_TRIES, OTP_COOLDOWN_S, OTP_MAX_PER_HOUR, TOKEN_TTL_MIN = 10, 3, 30, 5, 45
OTP_PURPOSE = "veteran_apply"


def _secret() -> bytes:
    return (settings.sales_secret_key or settings.jwt_secret or "change-me").encode("utf-8")


def _hash_code(phone: str, code: str) -> str:
    return hmac.new(_secret(), f"otp|{phone}|{code}".encode("utf-8"), hashlib.sha256).hexdigest()


def make_token(phone: str, minutes: int = TOKEN_TTL_MIN) -> str:
    exp = int(time.time()) + minutes * 60
    sig = hmac.new(_secret(), f"tok|{phone}|{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def token_ok(phone: str, token: str | None) -> bool:
    try:
        exp, sig = (token or "").split(".", 1)
        good = hmac.new(_secret(), f"tok|{phone}|{exp}".encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, good) and int(exp) >= time.time()
    except Exception:
        return False


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class OtpSendIn(BaseModel):
    mobile: str


class OtpCheckIn(BaseModel):
    mobile: str
    otp: str


@public.post("/{code}/otp/send")
def otp_send(code: str, body: OtpSendIn, request: Request, sdb: Session = Depends(get_sales_db)):
    _link(sdb, code)
    ip = (request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "?"))
    phone = L.norm_phone(body.mobile)
    if len(re.sub(r"\D", "", phone)) < 10 or (phone.startswith("+") and not phone.startswith("+91")):
        raise HTTPException(422, "Please write a valid Indian mobile number.")
    if _too_many("otp|" + ip):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many requests from this connection. Please try again later.")
    now = L.now()
    recent = sdb.scalars(select(SalesOtp).where(SalesOtp.purpose == OTP_PURPOSE, SalesOtp.phone == phone, SalesOtp.sent_at > now - timedelta(hours=1)).order_by(SalesOtp.id.desc())).all()
    if len(recent) >= OTP_MAX_PER_HOUR:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many codes were sent to this number. Please try again in an hour.")
    if recent and (now - _aware(recent[0].sent_at)).total_seconds() < OTP_COOLDOWN_S:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, f"Please wait {OTP_COOLDOWN_S} seconds before asking for another code.")
    otp = f"{secrets.randbelow(1_000_000):06d}"
    sdb.add(SalesOtp(purpose=OTP_PURPOSE, phone=phone, code_hash=_hash_code(phone, otp), expires_at=now + timedelta(minutes=OTP_TTL_MIN)))
    sdb.commit()
    out = {"ok": True, "expires_in_minutes": OTP_TTL_MIN, "resend_after_seconds": OTP_COOLDOWN_S}
    if settings.veteran_otp_test_mode:  # local preview only
        out["test_code"] = otp
        return out
    from app.services.whatsapp_service import send_partner_agreement_otp_whatsapp

    if not send_partner_agreement_otp_whatsapp(phone, otp):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "We could not send the code on WhatsApp right now. Please try again, or call 1800 11 9515.")
    return out


@public.post("/{code}/otp/verify")
def otp_verify(code: str, body: OtpCheckIn, sdb: Session = Depends(get_sales_db)):
    _link(sdb, code)
    phone = L.norm_phone(body.mobile)
    now = L.now()
    row = sdb.scalar(select(SalesOtp).where(SalesOtp.purpose == OTP_PURPOSE, SalesOtp.phone == phone, SalesOtp.verified_at.is_(None)).order_by(SalesOtp.id.desc()))
    if row is None or _aware(row.expires_at) < now:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The code has expired. Please ask for a new one.")
    if row.attempts >= OTP_MAX_TRIES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Too many wrong tries. Please ask for a new code.")
    row.attempts += 1
    if not hmac.compare_digest(row.code_hash, _hash_code(phone, re.sub(r"\D", "", body.otp or ""))):
        sdb.commit()
        left = OTP_MAX_TRIES - row.attempts
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That code is not right." + (f" {left} tries left." if left > 0 else " Please ask for a new code."))
    row.verified_at = now
    sdb.commit()
    return {"ok": True, "token": make_token(phone), "valid_minutes": TOKEN_TTL_MIN}


class ApplyIn(BaseModel):
    otp_token: Optional[str] = None  # given by the OTP check for this mobile
    key: str = Field(min_length=8, max_length=64)  # made by the page once, so a retry never makes a second application
    name: str
    mobile: str
    state: str
    district: str
    pincode: str
    category: str
    premises: str
    business_name: Optional[str] = None
    email: Optional[str] = None
    investment: Optional[str] = None
    locality: Optional[str] = None
    id_type: Optional[str] = None
    id_number: Optional[str] = None
    want_callback: bool = False
    want_whatsapp: bool = False
    privacy_ok: bool = False
    website: Optional[str] = None  # a hidden field only a bot fills


def _clean(value: str | None, limit: int) -> str:
    return re.sub(r"\s+", " ", (value or "").strip())[:limit]


@public.post("/{code}")
def apply(code: str, body: ApplyIn, request: Request, sdb: Session = Depends(get_sales_db), main_db: Session = Depends(get_db)):
    ip = (request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "?"))
    if body.website:  # a bot: say it worked, make nothing
        return {"ok": True, "reference": "VU-0000"}
    if _too_many(ip):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many applications from this connection. Please try again later.")
    link = _link(sdb, code)

    name = _clean(body.name, 120)
    phone = L.norm_phone(body.mobile)
    pin = re.sub(r"\D", "", body.pincode or "")
    if len(name) < 2:
        raise HTTPException(422, "Please write your full name.")
    if len(re.sub(r"\D", "", phone)) < 10:
        raise HTTPException(422, "Please write a valid mobile number.")
    if len(pin) != 6:
        raise HTTPException(422, "Please write a 6 digit PIN code.")
    if not _clean(body.state, 100) or not _clean(body.district, 100):
        raise HTTPException(422, "Please choose your state and district.")
    if not token_ok(phone, body.otp_token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Please verify your mobile number with the OTP first.")
    if body.category not in CATEGORIES:
        raise HTTPException(422, "Please choose who you are.")
    if body.premises not in PREMISES:
        raise HTTPException(422, "Please say whether you have premises.")
    if body.investment and body.investment not in INVESTMENT:
        raise HTTPException(422, "Please choose an investment range from the list.")
    if not body.privacy_ok:
        raise HTTPException(422, "Please accept the privacy notice to apply.")
    email = _clean(body.email, 255) or None
    if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(422, "Please check the email address.")

    # the same form sent twice (a retry) answers with the first application
    same = sdb.scalar(select(SalesLead).where(SalesLead.campaign == CAMPAIGN, SalesLead.application_key == body.key))
    if same is not None:
        return {"ok": True, "reference": same.application_ref, "repeat": True}

    # one application per campaign and mobile
    earlier = sdb.scalar(select(SalesLead).where(SalesLead.campaign == CAMPAIGN, SalesLead.phone == phone).order_by(SalesLead.id))
    enquiry = earlier if (earlier is not None and earlier.applicant_category is None) else None  # began on WhatsApp: the form completes it
    if earlier is not None and enquiry is None:
        if _clean(body.district, 100).lower() != (earlier.district or "").lower():
            earlier.territory_review = True  # the coordinator decides; nothing is reset
            L.log(sdb, earlier, "system", f"Applied again from a different district ({_clean(body.district, 100)}, link {link.label}). Territory needs a coordinator's review.")
        else:
            L.log(sdb, earlier, "system", f"Applied again through {link.label}. Contact choices were refreshed.")
        earlier.consent_callback = bool(body.want_callback)
        earlier.consent_whatsapp = bool(body.want_whatsapp)
        earlier.consent_at = L.now()
        earlier.consent_version = CONSENT_VERSION
        sdb.commit()
        return {"ok": True, "reference": earlier.application_ref, "repeat": True}

    details = "; ".join(filter(None, [
        f"Category: {body.category}", f"Premises: {body.premises}",
        f"Investment: {body.investment}" if body.investment else "", f"Business: {_clean(body.business_name, 150)}" if body.business_name else "",
        f"Locality: {_clean(body.locality, 150)}" if body.locality else "",
    ]))
    if enquiry is not None:
        lead = enquiry
        lead.name, lead.email, lead.state, lead.district, lead.pincode = name, email, _clean(body.state, 100), _clean(body.district, 100), pin
        lead.place = _clean(body.locality, 150) or None
        lead.item, lead.details, lead.message = "Army Appliance Store application", details, details
        if not lead.owner_user_id:
            lead.owner_user_id = link.owner_user_id or link.fallback_user_id
    else:
        lead, _made = L.create_lead(main_db, sdb, {
            "name": name, "phone": phone, "email": email, "item": "Army Appliance Store application", "place": _clean(body.locality, 150) or None,
            "state": _clean(body.state, 100), "district": _clean(body.district, 100), "pincode": pin, "country": "India",
            "source": link.source, "channel": "web", "lead_type": "csd", "csd_tier": "retailer", "details": details, "message": details,
            "owner_user_id": link.owner_user_id or link.fallback_user_id, "allow_duplicate": True,
        })
    lead.campaign = CAMPAIGN
    lead.application_key = body.key
    lead.link_code = link.code
    lead.applicant_category = body.category
    lead.premises = body.premises
    lead.investment_range = body.investment
    lead.requested_dealer_type = "CSD Dealer"
    lead.application_stage = "new"
    lead.consent_callback = bool(body.want_callback)
    lead.consent_whatsapp = bool(body.want_whatsapp)
    lead.consent_version = CONSENT_VERSION
    lead.consent_at = L.now()
    lead.follow_up_on = next_business_day()
    lead.application_ref = lead.application_ref or f"VU-{lead.id:04d}"
    number = re.sub(r"\s+", "", body.id_number or "")
    if number and body.id_type in ID_TYPES:
        lead.id_type = body.id_type
        lead.id_last4 = number[-4:]
        lead.id_sealed = secrets_box.seal({"number": number})
    L.log(sdb, lead, "system", f"Army Appliance Store application {lead.application_ref} received through {link.label}. First task: {lead.follow_up_on:%d %b %Y}.")
    army_messages.send_event(main_db, sdb, lead, "receipt", [name, lead.application_ref])
    sdb.commit()
    return {"ok": True, "reference": lead.application_ref}


# ---------------- for the team: links per board or association ----------------
class LinkIn(BaseModel):
    label: str
    source: str = "Website"
    state: Optional[str] = None
    district: Optional[str] = None
    owner_user_id: Optional[int] = None
    fallback_user_id: Optional[int] = None


def form_url(code: str) -> str:
    """The address people are given: the INDcool website page when it is set, otherwise the CRM's own page."""
    base = (settings.army_form_base_url or "").strip()
    if base:
        return f"{base.rstrip('/')}/?c={code}"
    return f"{(settings.app_public_url or '').rstrip('/')}/army-store/{code}"


def install_public_cors(app) -> None:
    """Lets the INDcool website's application page call the public application API from another domain.
    Only this API and only the listed websites; the rest of the CRM keeps its normal CORS rules."""
    from fastapi import Response

    allowed = {o.strip() for o in (settings.army_form_origins or "").split(",") if o.strip()}

    @app.middleware("http")
    async def army_store_cors(request, call_next):
        origin = request.headers.get("origin", "")
        if not request.url.path.startswith("/api/public/veteran-udyam") or origin not in allowed:
            return await call_next(request)
        headers = {"Access-Control-Allow-Origin": origin, "Vary": "Origin", "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                   "Access-Control-Allow-Headers": "content-type", "Access-Control-Max-Age": "600"}
        if request.method == "OPTIONS":
            return Response(status_code=204, headers=headers)
        response = await call_next(request)
        for k, v in headers.items():
            response.headers[k] = v
        return response


def _out(row: SalesCampaignLink, n: int = 0) -> dict:
    return {
        "id": row.id, "code": row.code, "label": row.label, "source": row.source, "state": row.state, "district": row.district,
        "owner_user_id": row.owner_user_id, "fallback_user_id": row.fallback_user_id, "is_active": row.is_active, "applications": n,
        "path": f"/army-store/{row.code}", "url": form_url(row.code),
    }


@admin.get("/links")
def list_links(ctx: Ctx = Depends(require("connect")), sdb: Session = Depends(get_sales_db)):
    counts = dict(sdb.execute(select(SalesLead.link_code, func.count()).where(SalesLead.campaign == CAMPAIGN).group_by(SalesLead.link_code)).all())
    rows = sdb.scalars(select(SalesCampaignLink).where(SalesCampaignLink.campaign == CAMPAIGN).order_by(SalesCampaignLink.id)).all()
    return [_out(r, counts.get(r.code, 0)) for r in rows]


@admin.post("/links", status_code=status.HTTP_201_CREATED)
def add_link(body: LinkIn, ctx: Ctx = Depends(require("connect")), sdb: Session = Depends(get_sales_db)):
    label = _clean(body.label, 120)
    if not label:
        raise HTTPException(422, "Give the link a name, for example the board or association.")
    row = SalesCampaignLink(
        campaign=CAMPAIGN, code=secrets.token_urlsafe(9).lower().replace("_", "x").replace("-", "y"), label=label,
        source=_clean(body.source, 100) or "Website", state=body.state, district=body.district,
        owner_user_id=body.owner_user_id, fallback_user_id=body.fallback_user_id, is_active=True,
    )
    sdb.add(row)
    sdb.commit()
    return _out(row)


@admin.post("/links/{link_id}/off")
def switch_link(link_id: int, on: bool = False, ctx: Ctx = Depends(require("connect")), sdb: Session = Depends(get_sales_db)):
    row = sdb.get(SalesCampaignLink, link_id)
    if row is None or row.campaign != CAMPAIGN:
        raise HTTPException(404, "Link not found")
    row.is_active = on
    sdb.commit()
    return _out(row)


# ---------------- working an application: stage, approval lock, the funnel, the full ID ----------------
LOCKED_UNTIL_APPROVED = ("agreement", "payment", "live")
NEEDS_REASON = ("hold", "withdrawn", "rejected")


def _is_approver(ctx: Ctx) -> bool:
    return bool(ctx.is_admin or ctx.has("approve_disp"))


def _application(sdb: Session, lead_id: int, ctx: Ctx) -> SalesLead:
    lead = sdb.get(SalesLead, lead_id)
    if lead is None or lead.campaign != CAMPAIGN:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Application not found")
    if lead.owner_user_id != ctx.user.id and not ctx.has("see_all") and not ctx.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This application is not yours")
    return lead


class StageIn(BaseModel):
    stage: str
    reason: Optional[str] = None
    approval_ref: Optional[str] = None  # the written authorisation: who gave it, its reference and date
    briefing_at: Optional[str] = None  # when the briefing is booked, written as the coordinator likes


@admin.post("/leads/{lead_id}/stage")
def set_stage(lead_id: int, body: StageIn, ctx: Ctx = Depends(get_ctx_dep), sdb: Session = Depends(get_sales_db), main_db: Session = Depends(get_db)):
    lead = _application(sdb, lead_id, ctx)
    if body.stage not in STAGES:
        raise HTTPException(422, "Unknown stage")
    old = lead.application_stage or "new"
    reopening = old in NEEDS_REASON and body.stage not in NEEDS_REASON
    if reopening and not _is_approver(ctx):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an approver can reopen an application that was put on hold, withdrawn or rejected.")
    if body.stage in NEEDS_REASON and not _clean(body.reason, 300):
        raise HTTPException(422, "Write the reason.")
    if body.stage == "approved":
        if not _is_approver(ctx):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an approver can mark an application approved.")
        ref = _clean(body.approval_ref, 120) or lead.approval_ref
        if not ref:
            raise HTTPException(422, "Attach the written approval: who gave it, its reference and date.")
        lead.approval_ref, lead.approval_by, lead.approval_at = ref, ctx.user.id, L.now()
    if body.stage in LOCKED_UNTIL_APPROVED and not lead.approval_ref:
        raise HTTPException(status.HTTP_409_CONFLICT, "The written approval is not attached yet, so agreement, payment and going live are locked.")
    if body.stage == "live":
        problem = _not_ready_to_go_live(sdb, lead)
        if problem:
            raise HTTPException(status.HTTP_409_CONFLICT, problem)
    lead.application_stage = body.stage
    lead.stage_reason = _clean(body.reason, 300) or None if body.stage in NEEDS_REASON else None
    if body.stage == "live":
        lead.status = "won"
    if body.stage == "briefing" and _clean(body.briefing_at, 60):
        lead.briefing_at = _clean(body.briefing_at, 60)
        army_messages.send_event(main_db, sdb, lead, "briefing", [lead.name, lead.briefing_at, lead.application_ref or ""])
    L.log(sdb, lead, "system", f"Application stage: {STAGES.get(old, old)} to {STAGES[body.stage]}" + (f". Reason: {lead.stage_reason}" if lead.stage_reason else "") + (f". Approval: {lead.approval_ref}" if body.stage == "approved" else ""), ctx.user)
    sdb.commit()
    return L.lead_out(lead)


@admin.post("/leads/{lead_id}/territory-ok")
def territory_ok(lead_id: int, ctx: Ctx = Depends(get_ctx_dep), sdb: Session = Depends(get_sales_db)):
    lead = _application(sdb, lead_id, ctx)
    lead.territory_review = False
    L.log(sdb, lead, "system", "Territory checked and accepted", ctx.user)
    sdb.commit()
    return L.lead_out(lead)


@admin.post("/leads/{lead_id}/show-id")
def show_id(lead_id: int, ctx: Ctx = Depends(get_ctx_dep), sdb: Session = Depends(get_sales_db)):
    if not _is_approver(ctx):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an approver can see the full ID number.")
    lead = _application(sdb, lead_id, ctx)
    number = secrets_box.unseal(lead.id_sealed).get("number")
    if not number:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No ID number was given.")
    L.log(sdb, lead, "system", f"Full {lead.id_type or 'ID'} number was viewed by {ctx.user.name}", ctx.user)
    sdb.commit()
    return {"id_type": lead.id_type, "number": number}


@admin.get("/summary")
def summary(ctx: Ctx = Depends(get_ctx_dep), sdb: Session = Depends(get_sales_db)):
    rows = sdb.scalars(select(SalesLead).where(SalesLead.campaign == CAMPAIGN)).all()
    if not ctx.has("see_all") and not ctx.is_admin:
        rows = [r for r in rows if r.owner_user_id == ctx.user.id]
    today = date.today()
    closed = ("withdrawn", "rejected")
    by_stage = {k: 0 for k in STAGES}
    table: dict[tuple, dict] = {}
    for r in rows:
        st = r.application_stage or "new"
        by_stage[st] = by_stage.get(st, 0) + 1
        key = (r.district or "-", r.source)
        t = table.setdefault(key, {"district": key[0], "source": key[1], "applications": 0, "qualified": 0, "live": 0})
        t["applications"] += 1
        t["qualified"] += 1 if st not in ("new",) + closed else 0
        t["live"] += 1 if st == "live" else 0
    open_rows = [r for r in rows if (r.application_stage or "new") not in closed + ("live",)]
    return {
        "stages": [{"key": k, "label": v, "count": by_stage.get(k, 0)} for k, v in STAGES.items()],
        "totals": {
            "applications": len(rows),
            "qualified": sum(1 for r in rows if (r.application_stage or "new") not in ("new",) + closed),
            "approvals_pending": by_stage.get("approval", 0),
            "overdue": sum(1 for r in open_rows if r.follow_up_on and r.follow_up_on < today),
            "territory_review": sum(1 for r in rows if r.territory_review),
            "live": by_stage.get("live", 0),
        },
        "by_district_source": sorted(table.values(), key=lambda x: -x["applications"]),
    }


# ---------------- money, stock, and the Dealer Master record ----------------
def _amount(sdb: Session, key: str) -> Decimal:
    return Decimal(L.get_setting(sdb, key) or "0")


def _payments(sdb: Session, lead_id: int) -> list[SalesArmyPayment]:
    return list(sdb.scalars(select(SalesArmyPayment).where(SalesArmyPayment.lead_id == lead_id).order_by(SalesArmyPayment.id)))


def _verified_total(rows: list[SalesArmyPayment], kind: str) -> Decimal:
    return sum((r.amount for r in rows if r.kind == kind and r.status == "verified"), Decimal("0"))


def _not_ready_to_go_live(sdb: Session, lead: SalesLead) -> str | None:
    rows = _payments(sdb, lead.id)
    need_sec, need_stock = _amount(sdb, "army_security_amount"), _amount(sdb, "army_stock_amount")
    if _verified_total(rows, "security") < need_sec:
        return f"The security of Rs {need_sec:,.0f} is not verified by Finance yet."
    if _verified_total(rows, "stock") < need_stock:
        return f"The opening stock payment of Rs {need_stock:,.0f} is not verified by Finance yet."
    if lead.stock_ready_at is None:
        return "Operations has not confirmed that the opening stock is ready."
    return None


def _pay_out(r: SalesArmyPayment, names: dict[int, str]) -> dict:
    return {
        "id": r.id, "kind": r.kind, "amount": float(r.amount), "received_on": r.received_on.isoformat(), "mode": r.mode, "reference": r.reference,
        "receipt_no": r.receipt_no, "invoice_no": r.invoice_no, "note": r.note, "status": r.status, "recorded_by": names.get(r.recorded_by or 0, ""),
        "verified_by": names.get(r.verified_by or 0, ""), "verified_at": L.aware(r.verified_at).isoformat() if r.verified_at else None,
        "reject_reason": r.reject_reason, "refund_amount": float(r.refund_amount) if r.refund_amount is not None else None,
        "refunded_at": L.aware(r.refunded_at).isoformat() if r.refunded_at else None, "refund_ref": r.refund_ref,
    }


def _names(main_db: Session, ids: set[int]) -> dict[int, str]:
    from app.models.user import User

    ids = {i for i in ids if i}
    return {u.id: u.name for u in main_db.scalars(select(User).where(User.id.in_(ids)))} if ids else {}


def _money_view(sdb: Session, main_db: Session, lead: SalesLead) -> dict:
    rows = _payments(sdb, lead.id)
    names = _names(main_db, {i for r in rows for i in (r.recorded_by, r.verified_by)} | {lead.stock_ready_by or 0})
    messages = sdb.scalars(select(SalesArmyMessage).where(SalesArmyMessage.lead_id == lead.id)).all()
    return {
        "need_security": float(_amount(sdb, "army_security_amount")), "need_stock": float(_amount(sdb, "army_stock_amount")),
        "payments": [_pay_out(r, names) for r in rows],
        "stock_ready_at": L.aware(lead.stock_ready_at).isoformat() if lead.stock_ready_at else None, "stock_ready_ref": lead.stock_ready_ref,
        "stock_ready_by": names.get(lead.stock_ready_by or 0, ""), "not_ready": _not_ready_to_go_live(sdb, lead),
        "dealer_registration_no": lead.dealer_registration_no, "briefing_at": lead.briefing_at,
        "messages": [{"event": m.event, "status": m.status, "detail": m.detail} for m in messages],
    }


@admin.get("/leads/{lead_id}/money")
def money(lead_id: int, ctx: Ctx = Depends(get_ctx_dep), sdb: Session = Depends(get_sales_db), main_db: Session = Depends(get_db)):
    return _money_view(sdb, main_db, _application(sdb, lead_id, ctx))


class PaymentIn(BaseModel):
    kind: str
    amount: float
    received_on: date
    mode: Optional[str] = None
    reference: Optional[str] = None
    receipt_no: str
    invoice_no: Optional[str] = None
    note: Optional[str] = None


@admin.post("/leads/{lead_id}/payments", status_code=status.HTTP_201_CREATED)
def add_payment(lead_id: int, body: PaymentIn, ctx: Ctx = Depends(get_ctx_dep), sdb: Session = Depends(get_sales_db), main_db: Session = Depends(get_db)):
    lead = _application(sdb, lead_id, ctx)
    if not lead.approval_ref:
        raise HTTPException(status.HTTP_409_CONFLICT, "Payments are locked until the written approval is attached.")
    if (lead.application_stage or "new") not in ("agreement", "payment"):
        raise HTTPException(status.HTTP_409_CONFLICT, "Record payments once the application is at the Agreement or Payment stage.")
    if body.kind not in ("security", "stock"):
        raise HTTPException(422, "Choose security or opening stock.")
    if body.amount <= 0:
        raise HTTPException(422, "Write the amount received.")
    if not _clean(body.receipt_no, 60):
        raise HTTPException(422, "Write the receipt number.")
    if body.kind == "stock" and not _clean(body.invoice_no, 60):
        raise HTTPException(422, "Write the stock invoice number.")
    if any(r.kind == body.kind and r.status != "rejected" for r in _payments(sdb, lead.id)):
        raise HTTPException(status.HTTP_409_CONFLICT, f"A {body.kind} payment is already recorded. If it was wrong, Finance rejects it first.")
    row = SalesArmyPayment(
        lead_id=lead.id, kind=body.kind, amount=Decimal(str(body.amount)), received_on=body.received_on, mode=_clean(body.mode, 20) or None,
        reference=_clean(body.reference, 120) or None, receipt_no=_clean(body.receipt_no, 60), invoice_no=_clean(body.invoice_no, 60) or None,
        note=_clean(body.note, 300) or None, status="recorded", recorded_by=ctx.user.id,
    )
    sdb.add(row)
    if (lead.application_stage or "new") == "agreement":
        lead.application_stage = "payment"
    L.log(sdb, lead, "system", f"{'Security' if body.kind == 'security' else 'Opening stock'} payment of Rs {body.amount:,.0f} recorded, receipt {row.receipt_no}. Waiting for Finance.", ctx.user)
    sdb.commit()
    return _money_view(sdb, main_db, lead)


class VerifyIn(BaseModel):
    reject_reason: Optional[str] = None


def _finance(ctx: Ctx) -> None:
    if not (ctx.is_admin or ctx.has("army_finance")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Finance can verify or refund Army Store payments.")


@admin.post("/payments/{payment_id}/verify")
def verify_payment(payment_id: int, ctx: Ctx = Depends(get_ctx_dep), sdb: Session = Depends(get_sales_db), main_db: Session = Depends(get_db)):
    _finance(ctx)
    row = sdb.get(SalesArmyPayment, payment_id)
    if row is None:
        raise HTTPException(404, "Payment not found")
    lead = sdb.get(SalesLead, row.lead_id)
    if row.status != "recorded":
        raise HTTPException(status.HTTP_409_CONFLICT, f"This payment is already {row.status}.")
    if row.recorded_by == ctx.user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You recorded this payment, so someone else must verify it.")
    row.status, row.verified_by, row.verified_at = "verified", ctx.user.id, L.now()
    L.log(sdb, lead, "system", f"{row.kind.title()} payment of Rs {float(row.amount):,.0f} verified by Finance ({ctx.user.name}).", ctx.user)
    sdb.commit()
    return _money_view(sdb, main_db, lead)


@admin.post("/payments/{payment_id}/reject")
def reject_payment(payment_id: int, body: VerifyIn, ctx: Ctx = Depends(get_ctx_dep), sdb: Session = Depends(get_sales_db), main_db: Session = Depends(get_db)):
    _finance(ctx)
    row = sdb.get(SalesArmyPayment, payment_id)
    if row is None:
        raise HTTPException(404, "Payment not found")
    if row.status == "rejected":
        raise HTTPException(status.HTTP_409_CONFLICT, "Already rejected.")
    if row.refunded_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This payment was refunded.")
    if not _clean(body.reject_reason, 300):
        raise HTTPException(422, "Write the reason.")
    lead = sdb.get(SalesLead, row.lead_id)
    row.status, row.reject_reason, row.verified_by, row.verified_at = "rejected", _clean(body.reject_reason, 300), ctx.user.id, L.now()
    L.log(sdb, lead, "system", f"{row.kind.title()} payment rejected by Finance: {row.reject_reason}", ctx.user)
    sdb.commit()
    return _money_view(sdb, main_db, lead)


class RefundIn(BaseModel):
    amount: float
    refund_ref: str


@admin.post("/payments/{payment_id}/refund")
def refund_security(payment_id: int, body: RefundIn, ctx: Ctx = Depends(get_ctx_dep), sdb: Session = Depends(get_sales_db), main_db: Session = Depends(get_db)):
    _finance(ctx)
    row = sdb.get(SalesArmyPayment, payment_id)
    if row is None or row.kind != "security":
        raise HTTPException(404, "Security payment not found")
    if row.status != "verified" or row.refunded_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Only a verified security that has not been refunded can be refunded.")
    if body.amount <= 0 or Decimal(str(body.amount)) > row.amount:
        raise HTTPException(422, "The refund cannot be more than the security received.")
    if not _clean(body.refund_ref, 120):
        raise HTTPException(422, "Write the bank reference of the refund.")
    lead = sdb.get(SalesLead, row.lead_id)
    row.refund_amount, row.refund_ref, row.refunded_at = Decimal(str(body.amount)), _clean(body.refund_ref, 120), L.now()
    L.log(sdb, lead, "system", f"Security refunded: Rs {body.amount:,.0f}, reference {row.refund_ref}.", ctx.user)
    sdb.commit()
    return _money_view(sdb, main_db, lead)


class StockIn(BaseModel):
    ref: str


@admin.post("/leads/{lead_id}/stock-ready")
def stock_ready(lead_id: int, body: StockIn, ctx: Ctx = Depends(get_ctx_dep), sdb: Session = Depends(get_sales_db), main_db: Session = Depends(get_db)):
    if not (ctx.is_admin or ctx.has("army_ops")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Operations can confirm that the stock is ready.")
    lead = _application(sdb, lead_id, ctx)
    if _verified_total(_payments(sdb, lead.id), "stock") < _amount(sdb, "army_stock_amount"):
        raise HTTPException(status.HTTP_409_CONFLICT, "The stock payment is not verified by Finance yet.")
    if not _clean(body.ref, 120):
        raise HTTPException(422, "Write the order or dispatch number of the opening stock.")
    lead.stock_ready_at, lead.stock_ready_by, lead.stock_ready_ref = L.now(), ctx.user.id, _clean(body.ref, 120)
    L.log(sdb, lead, "system", f"Opening stock confirmed ready by Operations ({lead.stock_ready_ref}).", ctx.user)
    sdb.commit()
    return _money_view(sdb, main_db, lead)


@admin.post("/leads/{lead_id}/convert")
def convert_to_dealer(lead_id: int, ctx: Ctx = Depends(get_ctx_dep), sdb: Session = Depends(get_sales_db), main_db: Session = Depends(get_db)):
    """Makes (or links) the Dealer Master record once the outlet is live. Safe to repeat: the second call returns the same record."""
    if not (ctx.is_admin or ctx.has("army_convert")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an authorised person can make the Dealer Master record.")
    lead = _application(sdb, lead_id, ctx)
    if lead.dealer_registration_id:
        return {"registration_no": lead.dealer_registration_no, "created": False, "linked_existing": False}
    if (lead.application_stage or "new") != "live":
        raise HTTPException(status.HTTP_409_CONFLICT, "The outlet must be live first.")
    if not lead.approval_ref:
        raise HTTPException(status.HTTP_409_CONFLICT, "The written approval is not attached.")
    from app.models.partner_registration import PartnerRegistration
    from app.services import partner_registration as PR

    digits = re.sub(r"\D", "", lead.phone or "")[-10:]
    existing = main_db.scalar(select(PartnerRegistration).where(PartnerRegistration.mobile.like(f"%{digits}"))) if len(digits) == 10 else None
    if existing is None and lead.email:
        existing = main_db.scalar(select(PartnerRegistration).where(func.lower(PartnerRegistration.email) == lead.email.lower()))
    if existing is not None:
        # an existing dealer (for example a GeM partner) keeps its own classification; only a note is added
        note = f"Also an Army Appliance Store ({lead.application_ref}, approval: {lead.approval_ref})."
        existing.admin_remark = f"{existing.admin_remark}\n{note}".strip() if existing.admin_remark else note
        lead.dealer_registration_id, lead.dealer_registration_no = existing.id, existing.registration_no
        L.log(sdb, lead, "system", f"Linked to the existing Dealer Master record {existing.registration_no} ({existing.partner_type}). Its classification was not changed.", ctx.user)
        main_db.commit()
        sdb.commit()
        return {"registration_no": existing.registration_no, "created": False, "linked_existing": True, "partner_type": existing.partner_type}
    if not lead.email:
        raise HTTPException(422, "Add the applicant's email on the lead first. The Dealer Master record needs one.")
    outlet = f"Army Appliance Store, {lead.district or lead.state or ''}".strip(", ")
    row = PartnerRegistration(
        registration_no=PR.generate_registration_no(main_db), access_token=PR.generate_access_token(), partner_type="CSD Dealer",
        name=outlet, mobile=lead.phone, email=lead.email, contact_person_name=lead.name, city=lead.district, district=lead.district,
        state=lead.state, pincode=lead.pincode, firm_address=lead.place,
        remarks=f"Made from Army Appliance Store application {lead.application_ref} (INDcool Veteran Udyam Programme). Written approval: {lead.approval_ref}. Stock: {lead.stock_ready_ref or '-'}.",
        created_by=ctx.user.id,
    )
    main_db.add(row)
    main_db.flush()
    lead.dealer_registration_id, lead.dealer_registration_no = row.id, row.registration_no
    L.log(sdb, lead, "system", f"Dealer Master record {row.registration_no} made (CSD Dealer, {outlet}). Onboarding continues there.", ctx.user)
    main_db.commit()
    sdb.commit()
    return {"registration_no": row.registration_no, "created": True, "linked_existing": False, "partner_type": row.partner_type}


class AmountsIn(BaseModel):
    security: float
    stock: float


@admin.get("/settings")
def get_army_settings(ctx: Ctx = Depends(get_ctx_dep), sdb: Session = Depends(get_sales_db)):
    return {"security": float(_amount(sdb, "army_security_amount")), "stock": float(_amount(sdb, "army_stock_amount")),
            "buyer_link": _wa_url("I want to buy from the Army Appliance Store."), "apply_link": _wa_url("I want to apply for the INDcool Veteran Udyam Programme (Army Appliance Store).")}


@admin.put("/settings")
def put_army_settings(body: AmountsIn, ctx: Ctx = Depends(get_ctx_dep), sdb: Session = Depends(get_sales_db)):
    if not ctx.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only an admin can change the amounts.")
    if body.security < 0 or body.stock < 0:
        raise HTTPException(422, "The amounts cannot be negative.")
    L.set_setting(sdb, "army_security_amount", str(int(body.security)))
    L.set_setting(sdb, "army_stock_amount", str(int(body.stock)))
    sdb.commit()
    return {"security": body.security, "stock": body.stock}
