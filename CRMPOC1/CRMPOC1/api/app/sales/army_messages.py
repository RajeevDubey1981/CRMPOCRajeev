"""Army Appliance Store: the programme's WhatsApp messages, and what happens when someone writes to us about it.

Outgoing (receipt, briefing): sent only if the person agreed to WhatsApp updates, has not stopped messages, WhatsApp is on and a
Meta-approved template is set. Otherwise nothing is sent, the reason is kept, and the lead gets a note to follow up by call.
Each event is sent once per application. Incoming: a message that names the programme becomes an enquiry (or a reply on the
existing application, shown to the owner); a message from a buyer goes into Sales as an ordinary CSD lead.
"""

from __future__ import annotations

import logging
import re

import requests
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.sales import leads as L
from app.sales.models import SalesArmyMessage, SalesCampaignLink, SalesLead

logger = logging.getLogger(__name__)

CAMPAIGN = "veteran_udyam"
APPLY_WORDS = re.compile(r"veteran\s+udyam|army\s+(?:appliance\s+)?store.*(apply|franchise|dealer|open)|(apply|franchise|dealer|open).*army\s+(?:appliance\s+)?store", re.I)
BUY_WORDS = re.compile(r"army\s+(?:appliance\s+)?store.*(buy|customer|purchase|price|canteen)|(buy|purchase).*army\s+(?:appliance\s+)?store", re.I)
TEMPLATES = {"receipt": "wa_army_receipt_template", "briefing": "wa_army_briefing_template"}


def wa_number(phone: str | None) -> str | None:
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 10:
        return "91" + digits
    if len(digits) == 12 and digits.startswith("91"):
        return digits
    return None  # a foreign number: the programme messages Indian numbers only for now


def _post(recipient: str, template: str, params: list[str]) -> tuple[bool, str]:
    """One template message through the WhatsApp Cloud API. Replaced in tests."""
    number_id = (settings.wa_phone_number_id or "").strip()
    token = re.sub(r"^Bearer\s+", "", (settings.wa_access_token or "").strip(), flags=re.IGNORECASE)
    if not number_id or not token:
        return False, "WhatsApp is not configured on the server"
    body = {
        "messaging_product": "whatsapp", "to": recipient, "type": "template",
        "template": {"name": template, "language": {"code": (settings.wa_template_language or "en_US").strip()},
                     "components": [{"type": "body", "parameters": [{"type": "text", "text": (p or "-")[:100]} for p in params]}]},
    }
    try:
        r = requests.post(f"https://graph.facebook.com/{settings.whatsapp_api_version}/{number_id}/messages", json=body,
                          headers={"Authorization": f"Bearer {token}"}, timeout=20)
        if r.ok:
            return True, ""
        return False, f"WhatsApp refused it ({r.status_code})"
    except requests.RequestException as exc:
        return False, f"Could not reach WhatsApp ({type(exc).__name__})"


def _stopped(main_db: Session | None, digits: str) -> bool:
    """Has this number said STOP, in the chat inbox or on the Marketing stop list?"""
    try:
        if main_db is not None:
            from app.models.whatsapp import WaConversation

            conv = main_db.scalar(select(WaConversation).where(WaConversation.wa_phone == digits))
            if conv is not None and conv.opted_out:
                return True
        from app.marketing.db import marketing_enabled, new_marketing_session
        from app.marketing.models import MkConsent

        if marketing_enabled():
            m = new_marketing_session()
            try:
                return m.scalar(select(MkConsent.id).where(MkConsent.contact_key.in_([digits[-10:], digits]), MkConsent.channel.in_(["all", "whatsapp"]))) is not None
            finally:
                m.close()
    except Exception:  # noqa: BLE001
        logger.exception("could not check the stop list")
    return False


def send_event(main_db: Session | None, sdb: Session, lead: SalesLead, event: str, params: list[str]) -> str:
    """Send the event's message once. Returns sent, skipped or failed. Never raises."""
    try:
        row = sdb.scalar(select(SalesArmyMessage).where(SalesArmyMessage.lead_id == lead.id, SalesArmyMessage.event == event))
        if row is not None and row.status == "sent":
            return "sent"  # a retry never sends it twice
        status, detail = "skipped", ""
        recipient = wa_number(lead.phone)
        template = (getattr(settings, TEMPLATES[event], "") or "").strip()
        if not lead.consent_whatsapp:
            detail = "no WhatsApp consent"
        elif recipient is None:
            detail = "not an Indian mobile number"
        elif _stopped(main_db, recipient):
            detail = "the person asked us to stop messages"
        elif not settings.whatsapp_enabled:
            detail = "WhatsApp sending is off"
        elif not template:
            detail = "the message template is not set up yet"
        else:
            ok, why = _post(recipient, template, params)
            status, detail = ("sent", "") if ok else ("failed", why)
        if row is None:
            row = SalesArmyMessage(lead_id=lead.id, event=event, status=status, detail=detail or None)
            sdb.add(row)
        else:
            row.status, row.detail = status, detail or None
        if status != "sent":
            L.log(sdb, lead, "system", f"WhatsApp {event} message not sent: {detail}. Follow up by call or another channel the person chose.")
        else:
            L.log(sdb, lead, "system", f"WhatsApp {event} message sent")
        sdb.flush()
        return status
    except Exception:  # noqa: BLE001
        logger.exception("army store message failed")
        return "failed"


# ---------------- incoming WhatsApp ----------------
def _form_link(sdb: Session) -> str | None:
    link = sdb.scalar(select(SalesCampaignLink).where(SalesCampaignLink.campaign == CAMPAIGN, SalesCampaignLink.is_active.is_(True), SalesCampaignLink.district.is_(None)).order_by(SalesCampaignLink.id))
    link = link or sdb.scalar(select(SalesCampaignLink).where(SalesCampaignLink.campaign == CAMPAIGN, SalesCampaignLink.is_active.is_(True)).order_by(SalesCampaignLink.id))
    if link is None:
        return None
    from app.sales.veteran import form_url

    url = form_url(link.code)
    return url if url.startswith("http") else None


def handle_inbound(main_db: Session, conv_id: int, msg_id: int) -> None:
    """Called for each new incoming WhatsApp text. Never lets a failure reach the webhook."""
    try:
        from app.models.whatsapp import WaConversation, WaMessage
        from app.sales.db import new_sales_session, sales_enabled

        if not sales_enabled():
            return
        msg = main_db.get(WaMessage, msg_id)
        conv = main_db.get(WaConversation, conv_id)
        if msg is None or conv is None or msg.msg_type != "text" or not (msg.body or "").strip():
            return
        text = msg.body.strip()
        apply_intent, buy_intent = bool(APPLY_WORDS.search(text)), bool(BUY_WORDS.search(text))
        phone = L.norm_phone(conv.wa_phone)
        sdb = new_sales_session()
        try:
            existing = sdb.scalar(select(SalesLead).where(SalesLead.campaign == CAMPAIGN, SalesLead.phone == phone).order_by(SalesLead.id))
            if existing is not None:
                existing.last_contact_at = L.now()
                L.log(sdb, existing, "system", f'The applicant wrote on WhatsApp: "{text[:200]}"')
                if existing.owner_user_id:
                    from app.sales import crm_link

                    crm_link.push_card(main_db, user_id=existing.owner_user_id, lead_id=existing.id, lead_no=existing.lead_no or "", action_type="sales_asked_again",
                                       title="An applicant replied on WhatsApp", message=f"{existing.name}: {text[:120]}", label="Open the application", status=existing.status)
                sdb.commit()
                return
            if buy_intent and not apply_intent:
                lead, made = L.create_lead(main_db, sdb, {
                    "name": conv.contact_name or phone, "phone": phone, "item": "Army Appliance Store: buyer enquiry", "message": text[:500],
                    "source": "Army Store customer QR", "channel": "whatsapp", "lead_type": "csd", "csd_tier": "end",
                })
                sdb.commit()
                return
            if apply_intent:
                lead, made = L.create_lead(main_db, sdb, {
                    "name": conv.contact_name or phone, "phone": phone, "item": "Army Appliance Store enquiry (WhatsApp)", "message": text[:500],
                    "source": "WhatsApp", "channel": "whatsapp", "lead_type": "csd", "csd_tier": "retailer", "allow_duplicate": True,
                })
                lead.campaign = CAMPAIGN
                lead.application_stage = "new"
                lead.requested_dealer_type = "CSD Dealer"
                lead.application_ref = f"VU-{lead.id:04d}"
                lead.follow_up_on = L.now().date()
                L.log(sdb, lead, "system", "An enquiry from WhatsApp. It stays an enquiry until the application form is filled in.")
                sdb.commit()
                link = _form_link(sdb)
                if link and not conv.opted_out:
                    from app.services import whatsapp_inbox

                    try:
                        whatsapp_inbox.send_text(main_db, conv, f"Thank you for your interest in the INDcool Veteran Udyam Programme (Army Appliance Store), a Veteran Welfare & Empowerment Initiative by Major General Ramesh Chandra Padhi (Retd.). Please fill in the application here: {link}", None)
                    except whatsapp_inbox.SendError:
                        logger.info("army store form link not sent in chat")
        finally:
            sdb.close()
    except Exception:  # noqa: BLE001
        logger.exception("army store inbound message handling failed")
