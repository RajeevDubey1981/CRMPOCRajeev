"""Rejecting a service request for good, and the 48-hour window for the customer's documents.

A rejected request is closed: nothing can be changed on it and the customer registers a new one. Documents asked for
from now on must arrive within 48 hours: reminders at 24 and 40 hours, and at 48 hours the upload link dies, the
customer is told, and a request nobody is working on yet is rejected.
"""

from __future__ import annotations

import html
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.service import ServiceAssignment, ServiceDocument, ServiceRequest, ServiceRequestUnit, ServiceStatusLog
from app.services.email_service import send_email

logger = logging.getLogger(__name__)

WINDOW = timedelta(hours=48)
REMINDER_1_AFTER = timedelta(hours=24)
REMINDER_2_AFTER = timedelta(hours=40)

WHATSAPP_NUMBER = "+91 87969 26734"
WHATSAPP_LINK = "https://wa.me/918796926734"
TOLL_FREE = "1800 119 515"
REGISTER_LINK = "https://indcool.in/service-request"
TRACK_LINK = "https://indcool.in/ticket-status"
INSTALL_LINK = "https://indcool.in/installation-request"

# reason code -> (what staff pick, what the customer reads)
REJECT_REASONS: dict[str, tuple[str, str]] = {
    "no_fault": ("No fault found / no problem with customer", "No fault was found with the product."),
    "resolved": ("Already resolved", "The problem has already been resolved."),
    "duplicate": ("Duplicate request", "This matches a request already registered with us."),
    "documents": ("Customer documents not provided", "The documents we asked for were not received."),
    "not_covered": ("Not covered / not our product", "The request is not covered by our service terms or is not an INDcool product."),
    "cancelled": ("Customer cancelled", "The request was cancelled as you asked."),
    "other": ("Other", ""),
}

# once work is finished or money is moving, a request is no longer something to reject
NOT_REJECTABLE = {"Closed", "Cancelled", "Service Completed", "Completion Pending Approval", "Payment Requested", "Payment Completed"}
# the 48-hour expiry only rejects a request that nobody has started working on
IDLE_STATUSES = {"New", "Service Team Review", "Admin Review Document"}

CLOSED_MESSAGE = "This service request was rejected and is closed. A new service request has to be registered."
EXPIRED_MESSAGE = (
    "This upload link has expired. You had not uploaded valid warranty claim documents, such as your invoice and "
    f"warranty certificate or card, within 48 hours. Please register a new service request at {REGISTER_LINK} or call {TOLL_FREE}."
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def start_document_window(service: ServiceRequest) -> None:
    """Called every time a document upload link is sent: the customer has 48 hours from now."""
    service.doc_expires_at = _now() + WINDOW
    service.doc_reminder1_at = None
    service.doc_reminder2_at = None
    service.doc_expired_at = None


def documents_received(db: Session, service: ServiceRequest) -> bool:
    if service.doc_expires_at is None:
        return False
    since = _aware(service.doc_expires_at) - WINDOW - timedelta(minutes=5)
    stamps = db.scalars(select(ServiceDocument.uploaded_at).where(ServiceDocument.service_request_id == service.id)).all()
    return any(_aware(stamp) is not None and _aware(stamp) >= since for stamp in stamps)


def upload_block_reason(db: Session, service: ServiceRequest) -> str | None:
    """Why the public upload link must not be used, or None."""
    if service.doc_expired_at is not None:
        return EXPIRED_MESSAGE
    if service.rejected_at is not None:
        return CLOSED_MESSAGE
    if service.doc_expires_at is not None and _now() >= _aware(service.doc_expires_at) and not documents_received(db, service):
        return EXPIRED_MESSAGE
    return None


def add_log(db: Session, service: ServiceRequest, action: str, *, old_status: str | None = None, user=None,
            remarks: str | None = None, metadata_json: str | None = None) -> None:
    db.add(ServiceStatusLog(
        service_request_id=service.id, action=action, old_status=old_status or service.status, new_status=service.status,
        performed_by=user.id if user else None, performed_role=user.role if user else "system",
        remarks=remarks, metadata_json=metadata_json, created_at=_now(),
    ))


def mark_rejected(db: Session, service: ServiceRequest) -> str:
    """Close the request for good and release whoever held it. Returns the status it had."""
    old_status = service.status
    now = _now()
    service.status = "Rejected"
    service.status_date = now
    service.rejected_at = now
    service.doc_expires_at = None
    service.assigned_engineer_id = None
    service.assigned_vendor_id = None
    service.completion_code = None
    for row in db.scalars(select(ServiceAssignment).where(ServiceAssignment.service_request_id == service.id, ServiceAssignment.is_active.is_(True))):
        row.is_active = False
    db.flush()
    return old_status


# ---------------------------------------------------------------- mails

def _register_link(kind: str) -> str:
    return INSTALL_LINK if kind == "installation" else REGISTER_LINK


def _buttons(kind: str = "service") -> str:
    style = "display:inline-block;background:#2a4a96;color:#ffffff;text-decoration:none;font-weight:bold;border-radius:6px;padding:10px 18px;margin:0 8px 8px 0"
    return f'<p><a href="{WHATSAPP_LINK}" style="{style}">Message us on WhatsApp</a><a href="{_register_link(kind)}" style="{style}">Register a new {kind} request</a></p>'


def _contacts_html(kind: str = "service") -> str:
    return (f"<p>WhatsApp: <b>{WHATSAPP_NUMBER}</b><br>Toll free: <b>{TOLL_FREE}</b><br>"
            f"{kind.capitalize()} registration: {_register_link(kind)}<br>Track a ticket: {TRACK_LINK}</p>")


def _contacts_text(kind: str = "service") -> str:
    return f"WhatsApp: {WHATSAPP_NUMBER} ({WHATSAPP_LINK})\nToll free: {TOLL_FREE}\n{kind.capitalize()} registration: {_register_link(kind)}\nTrack a ticket: {TRACK_LINK}"


def _wrap(inner: str) -> str:
    return f'<div style="font-family:Arial,sans-serif;font-size:14px;line-height:1.6;color:#1e293b">{inner}<p>Regards,<br>INDcool Service Team</p></div>'


def send_rejection_mail(to: str, customer_name: str | None, request_no: str, complaint_no: str | None,
                        raised_on: str, reason_for_customer: str, kind: str = "service") -> bool:
    name = (customer_name or "").strip() or "Customer"
    rows = [(f"{kind.capitalize()} request", request_no), ("Complaint number", complaint_no or "-"), ("Date raised", raised_on), ("Reason", reason_for_customer)]
    table = "".join(f'<tr><td style="border:1px solid #e2e8f0;padding:6px 10px"><b>{k}</b></td><td style="border:1px solid #e2e8f0;padding:6px 10px">{html.escape(str(v))}</td></tr>' for k, v in rows)
    next_step = (f"If you still need {kind}, please register a new {kind} request. This request is closed and cannot be reopened. "
                 "Keep your invoice and product serial number ready, and mention the old request number above.")
    body = _wrap(
        f"<p>Dear {html.escape(name)},</p><p>Thank you for contacting INDcool. We have reviewed your {kind} request and we are sorry that we are not able to take it forward at present.</p>"
        f'<table style="border-collapse:collapse">{table}</table><p>{next_step}</p>{_buttons(kind)}{_contacts_html(kind)}<p>We regret the inconvenience.</p>')
    text = (f"Dear {name},\n\nThank you for contacting INDcool. We have reviewed your {kind} request and we are sorry that we are not able to take it forward at present.\n\n"
            + "\n".join(f"{k}: {v}" for k, v in rows) + f"\n\n{next_step}\n\n{_contacts_text(kind)}\n\nWe regret the inconvenience.\n\nRegards,\nINDcool Service Team")
    return send_email(to, f"Your INDcool {kind} request {request_no} could not be accepted", body, text, template="service_rejected")


def send_reminder_mail(to: str, customer_name: str | None, request_no: str, upload_url: str, documents: list[str], expires_text: str, kind: str = "service") -> bool:
    name = (customer_name or "").strip() or "Customer"
    wanted = ["Purchase invoice or bill", "Warranty certificate or warranty card"]
    wanted += [d for d in documents if d and not any(w in d.lower() for w in ("invoice", "warranty", "bill"))]
    items = "".join(f"<li>{html.escape(d)}</li>" for d in wanted)
    style = "display:inline-block;background:#2a4a96;color:#ffffff;text-decoration:none;font-weight:bold;border-radius:6px;padding:10px 18px"
    body = _wrap(
        f"<p>Dear {html.escape(name)},</p><p>We asked you for documents for your {kind} request <b>{html.escape(request_no)}</b> and have not received them yet. "
        f"We cannot arrange the {kind} until they are uploaded. <b>Your upload link expires on {expires_text}.</b></p>"
        f"<p><b>Please upload your warranty claim documents:</b></p><ol>{items}</ol>"
        f'<p><a href="{html.escape(upload_url)}" style="{style}">Upload documents</a></p>'
        f"<p>If you have already uploaded them, please ignore this message.</p><p><b>Need help?</b></p>{_buttons(kind)}{_contacts_html(kind)}")
    text = (f"Dear {name},\n\nWe have not received the documents for your {kind} request {request_no}. Your upload link expires on {expires_text}.\n\n"
            + "\n".join(f"- {d}" for d in wanted) + f"\n\nUpload documents: {upload_url}\n\n{_contacts_text(kind)}\n\nRegards,\nINDcool Service Team")
    return send_email(to, f"Reminder: documents needed for your {kind} request {request_no}", body, text, template="service_document_reminder")


def send_expired_mail(to: str, customer_name: str | None, request_no: str, kind: str = "service") -> bool:
    name = (customer_name or "").strip() or "Customer"
    message = ("You have not uploaded valid warranty claim documents, such as your purchase invoice and warranty certificate or card, "
               f"for {kind} request {request_no} within 48 hours. The upload link has now expired.")
    after = f"If you still need {kind}, please register a new {kind} request and keep your purchase invoice and warranty certificate or card ready."
    body = _wrap(f"<p>Dear {html.escape(name)},</p><p><b>{html.escape(message)}</b></p><p>{after}</p>{_buttons(kind)}{_contacts_html(kind)}")
    text = f"Dear {name},\n\n{message}\n\n{after}\n\n{_contacts_text(kind)}\n\nRegards,\nINDcool Service Team"
    return send_email(to, f"Upload link expired: documents not received for {kind} request {request_no}", body, text, template="service_document_expired")


# ---------------------------------------------------------------- the 48-hour clock

def _expiry_text(value: datetime) -> str:
    return (_aware(value) + timedelta(hours=5, minutes=30)).strftime("%d/%m/%Y, %I:%M %p IST")


def process_document_windows(db: Session, now: datetime | None = None) -> dict[str, int]:
    """One pass of the clock. Safe to run as often as wanted: each mail is stamped and sent once."""
    from app.services.service_documents import build_public_upload_url, customer_document_types

    now = now or _now()
    done = {"reminders": 0, "expired": 0, "rejected": 0}
    rows = db.scalars(select(ServiceRequest).where(ServiceRequest.doc_expires_at.is_not(None), ServiceRequest.deleted_at.is_(None))).all()
    for service in rows:
        try:
            if service.status in NOT_REJECTABLE or service.status == "Rejected" or documents_received(db, service):
                service.doc_expires_at = None  # nothing left to wait for
                db.commit()
                continue
            expires = _aware(service.doc_expires_at)
            email = (service.customer_email or "").strip()
            if now >= expires:
                service.doc_expired_at = now
                has_unit_engineer = db.scalar(select(func.count()).select_from(ServiceRequestUnit).where(
                    ServiceRequestUnit.service_request_id == service.id, ServiceRequestUnit.assigned_engineer_id.is_not(None)))
                if service.status in IDLE_STATUSES and not service.assigned_engineer_id and not has_unit_engineer:
                    old = mark_rejected(db, service)
                    add_log(db, service, "Rejected", old_status=old, remarks="Documents not uploaded within 48 hours (automatic)")
                    done["rejected"] += 1
                else:
                    service.doc_expires_at = None
                    add_log(db, service, "Document Link Expired", remarks="Documents not uploaded within 48 hours; request left open because work has started")
                db.commit()
                sent = bool(email) and send_expired_mail(email, service.customer_name, service.request_no)
                add_log(db, service, "Expiry mail sent to customer" if sent else "Expiry mail not sent")
                db.commit()
                done["expired"] += 1
                continue
            started = expires - WINDOW
            number = 0
            if now >= started + REMINDER_2_AFTER and service.doc_reminder2_at is None:
                number = 2
                service.doc_reminder2_at = now
                service.doc_reminder1_at = service.doc_reminder1_at or now  # never two mails at once
            elif now >= started + REMINDER_1_AFTER and service.doc_reminder1_at is None:
                number = 1
                service.doc_reminder1_at = now
            if not number:
                continue
            db.commit()  # stamped first, so a failing mail server cannot repeat it every pass
            sent = bool(email) and send_reminder_mail(email, service.customer_name, service.request_no,
                                                      build_public_upload_url(service.document_access_token),
                                                      customer_document_types(db, service), _expiry_text(expires))
            add_log(db, service, f"Document reminder {number} {'sent' if sent else 'not sent'}")
            db.commit()
            done["reminders"] += 1
        except Exception:
            db.rollback()
            logger.exception("document window failed for service request %s", service.id)
    return done


# ---------------------------------------------------------------- installations

INSTALL_NOT_REJECTABLE = {"Completed", "Settlement Approved", "Payment Pending", "Cancelled", "Return Approved - Closed"}
INSTALL_IDLE = {"Pending", "Document Requested"}


def mark_installation_rejected(db: Session, inst) -> str:
    from app.models.order import OrderItem

    old_status = inst.status
    inst.status = "Rejected"
    inst.rejected_at = _now()
    inst.assigned_engineer = None
    inst.document_access_token_expires_at = _now()
    if inst.order_item_id is not None:
        item = db.get(OrderItem, inst.order_item_id)
        if item is not None:
            item.installation_status = "Not Requested"  # so it can be registered again
    db.flush()
    return old_status


def process_installation_windows(db: Session, now: datetime | None = None) -> dict[str, int]:
    from app.models.installation import InstallationDocument, InstallationRequest
    from app.services.installation_workflow import CUSTOMER_DOCUMENT_OPTIONS, document_upload_url, log_installation_action

    now = now or _now()
    done = {"reminders": 0, "expired": 0, "rejected": 0}
    # links that ran out more than a day ago are old history: never send a backlog of mails for them
    rows = db.scalars(select(InstallationRequest).where(
        InstallationRequest.document_access_token_expires_at.is_not(None),
        InstallationRequest.document_access_token_expires_at >= now - timedelta(hours=24),
        InstallationRequest.document_expired_notified_at.is_(None),
        InstallationRequest.rejected_at.is_(None),
    )).all()
    for inst in rows:
        try:
            email = (inst.customer_email or "").strip()
            if not email or inst.status in INSTALL_NOT_REJECTABLE:
                continue
            if db.scalar(select(InstallationDocument.id).where(InstallationDocument.installation_request_id == inst.id).limit(1)):
                continue
            expires = _aware(inst.document_access_token_expires_at)
            number_text = f"INST-{inst.id}"
            if now >= expires:
                inst.document_expired_notified_at = now
                if inst.status in INSTALL_IDLE and not inst.assigned_engineer:
                    old = mark_installation_rejected(db, inst)
                    log_installation_action(db, inst, action="Rejected", old_status=old, performed_role="system",
                                            remarks="Documents not uploaded within 48 hours (automatic)")
                    done["rejected"] += 1
                db.commit()
                sent = send_expired_mail(email, inst.customer_name, number_text, kind="installation")
                log_installation_action(db, inst, action="Expiry mail sent to customer" if sent else "Expiry mail not sent", performed_role="system")
                db.commit()
                done["expired"] += 1
                continue
            started = expires - WINDOW
            number = 0
            if now >= started + REMINDER_2_AFTER and inst.document_reminder_2_sent_at is None:
                number = 2
                inst.document_reminder_2_sent_at = now
                inst.document_reminder_1_sent_at = inst.document_reminder_1_sent_at or now
            elif now >= started + REMINDER_1_AFTER and inst.document_reminder_1_sent_at is None:
                number = 1
                inst.document_reminder_1_sent_at = now
            if not number:
                continue
            db.commit()
            sent = send_reminder_mail(email, inst.customer_name, number_text, document_upload_url(inst) or "",
                                      list(CUSTOMER_DOCUMENT_OPTIONS), _expiry_text(expires), kind="installation")
            log_installation_action(db, inst, action=f"Document reminder {number} {'sent' if sent else 'not sent'}", performed_role="system")
            db.commit()
            done["reminders"] += 1
        except Exception:
            db.rollback()
            logger.exception("document window failed for installation %s", inst.id)
    return done


_started = False


def _loop() -> None:
    from app.database import SessionLocal

    while True:
        time.sleep(600)
        try:
            with SessionLocal() as db:
                process_document_windows(db)
                process_installation_windows(db)
        except Exception:
            logger.exception("document window pass failed")


def start_document_window_runner() -> None:
    global _started
    if _started:
        return
    _started = True
    threading.Thread(target=_loop, name="service-documents", daemon=True).start()
