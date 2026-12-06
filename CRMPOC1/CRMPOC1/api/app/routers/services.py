from app.services.permissions import can_manage_service_workflow
from app.services.role_access import can_view_happy_code
import json
import secrets
import time
from datetime import date, datetime, timezone

from app.services.role_access import role_key as canonical_role_key, engineer_role_filter
from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from sqlalchemy import desc, exists, func, or_, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.parts.db import get_parts_db
from app.parts.models import ItemRequest as ItemRequestModel, SparePart
from app.parts import service as parts_service
from app.models.complaint import Complaint, ComplaintStatusLog
from app.models.order import Order, OrderItem
from app.models.payment import PaymentTransaction
from app.models.payment_approval import PaymentApprovalLog
from app.models.shortage_claim import ShortageClaim
from app.models.service import (
    ServiceApproval,
    ServiceAssignment,
    ServiceCompletion,
    ServiceDocument,
    ServiceDocumentRule,
    ServiceObservation,
    ServicePaymentRequest,
    ServiceNotification,
    ServiceRequest,
    ServiceRequestItem,
    ServiceRequestUnit,
    ServiceStatusLog,
    ServiceUnitAssignment,
)
from app.models.user import User
from app.models.vendor import Vendor
from app.schemas.serial import SerialLookup
from app.schemas.service import (
    ServiceRejectIn,
    SERVICE_STATUSES,
    ServiceApprovalIn,
    ServiceRecommendIn,
    ServiceApprovalOut,
    ServiceAddUnitBySerialIn,
    ServiceAssignUnitsIn,
    ServiceAssignmentIn,
    ServiceAssignmentOut,
    ServiceDeskReturnIn,
    ServiceDeskUserAssignIn,
    ServiceBulkApprovalIn,
    ServiceForwardIn,
    ServiceBulkForwardIn,
    ServiceBulkObservationsIn,
    ServiceBulkSerialVerifyIn,
    ServiceCompletionIn,
    ServiceCompletionIn,
    ServiceCompletionOut,
    ServiceCreate,
    ServiceDocumentOut,
    ServiceDocumentLinkOut,
    ServiceDocumentReviewIn,
    ServiceHistoryEntry,
    ServiceIdentifyCustomer,
    ServiceListItem,
    ServiceListResponse,
    ServiceObservationIn,
    ServiceObservationCancelIn,
    ServiceObservationOut,
    ServiceOrderItemSummary,
    ServiceOut,
    ServicePaymentRequestIn,
    ServicePaymentRequestOut,
    PaymentApprovalLogOut,
    ServicePaymentCompleteIn,
    AdminServicePaymentUpdate,
    ServicePublicDocumentContext,
    ServiceAssignUnitsByQuantityIn,
    ServiceRequestUnitOut,
    ServiceUnitBillingIn,
    ServiceSerialMismatchReturnIn,
    ServiceSerialVerifyIn,
    ServiceSerialReviewIn,
    ServiceSummary,
    ServiceUpdate,
    ServiceVerifyOrderIn,
    EngineerAssignedUnitGroup,
    MyPaymentRequestItem,
    MyPaymentsOut,
    MyPaymentsSummary,
)
from app.services.email_bounce import bounce_info, bounced_map
from app.services.engineer_service_scope import engineer_visible_service_filter
from app.services import service_closure
from app.services.phone_search import mobile_matches
from app.services.email_service import (
    send_document_upload_link_email,
    send_service_request_acknowledgment_email,
    send_service_unit_assignment_email,
)
from app.services.workflow_notifications import (
    after_service_approval,
    after_service_status_change,
    notify_customer_happy_code,
    notify_engineer_service_assigned,
    notify_payment_credited,
    notify_vendor_service_assigned,
)
from app.services.role_access import is_operations_admin, is_service_team, is_system_admin, role_key
from app.services.service_access import (
    SERVICE_DESK_ROLES,
    can_assign_service_desk_user,
    can_manage_field_assignments,
    can_view_all_service_requests,
    is_service_desk_user,
    is_service_operations_member,
    service_operations_can_work,
)
from app.services.file_service import save_upload, to_public_upload_path
from app.services.service_completion_code import clear_completion_code, issue_completion_code, validate_engineer_completion_code
from app.services.service_documents import (
    CUSTOMER_DOCUMENT_EXTENSIONS,
    CUSTOMER_DOCUMENT_MIME_TYPES,
    CUSTOMER_DOCUMENT_TYPES,
    build_public_upload_url,
    customer_document_types,
    customer_documents_approved,
    delete_service_request_graph,
    order_workflow_unlocked,
    on_enter_service_team_review,
    reset_service_workflow_from_status,
    service_workflow_is_revert,
    sync_document_workflow_status,
)
from app.services.serial_history import write_service_completion_serial_history
from app.services.service_serial import (
    associate_serial_with_service_order,
    find_customer_order_item_by_serial,
    find_order_item_by_serial as _find_order_item_by_serial_global,
    find_order_item_by_serial_on_order,
)
from app.services.service_units import (
    add_service_unit_by_serial,
    apply_service_billing_choice,
    apply_unit_billing_choice,
    assign_units_to_engineer_by_quantity,
    assign_units_to_engineer,
    BILLING_LOCKED_UNIT_STATUSES,
    build_engineer_unit_groups,
    build_order_item_summaries,
    build_unit_rows,
    engineer_has_unit_assignment,
    ensure_order_not_assigned_elsewhere,
    restore_assigned_placeholder_serials,
    verify_order_for_service,
)
from app.services.service_unit_workflow import (
    apply_serial_rule,
    backfill_unit_statuses,
    clean_serial,
    backfill_unit_verification_from_service,
    bulk_approve_units,
    bulk_submit_observations,
    bulk_verify_units,
    approve_unit,
    align_units_to_service_status,
    complete_unit,
    list_work_units,
    observations_for_service,
    raise_payment_for_unit,
    close_service_with_units,
    reopen_service_to_engineer,
    cancel_payment_for_unit,
    serial_matches_unit,
    submit_unit_observation,
    sync_aggregate_service_status,
    sync_service_request_from_units,
    verify_unit_serial,
    unit_requested_amount,
    requires_admin_approval,
    can_user_approve_amount,
    can_user_approve_at_all,
    can_user_forward_at_all,
    forward_unit_to_manager,
    bulk_forward_units,
    APPROVAL_CAP_AMOUNT,
    SERVICE_MANAGER_ROLES,
)
from app.services.payment_approval_workflow import (
    approval_stage_payload,
    ensure_current_stage_approver,
    first_payment_stage,
    installation_payment_approval_stages,
    is_final_stage,
    next_stage,
    notify_payment_stage,
    previous_stage,
    record_payment_approval,
    resolve_payment_stage_actions,
)
from app.services.pending_action_sync import sync_service_pending_actions
from app.services.ledger_events import post_job_payout



def _block_changes_to_rejected(request: Request, db: Session = Depends(get_db)) -> None:
    """A rejected request is closed for good: it can be read, never changed."""
    service_id = str(request.path_params.get("service_id") or "")
    if request.method in {"GET", "HEAD", "OPTIONS"} or not service_id.isdigit() or request.url.path.endswith("/reject"):
        return
    row = db.get(ServiceRequest, int(service_id))
    if row is not None and row.rejected_at is not None and not (request.method == "DELETE"):
        raise HTTPException(status.HTTP_409_CONFLICT, service_closure.CLOSED_MESSAGE)


router = APIRouter(prefix="/api/services", tags=["services"], dependencies=[Depends(_block_changes_to_rejected)])

SERVICE_STATUS_FLOW = {
    "New": {"Service Team Review", "Admin Review Document", "Cancelled"},
    "Service Team Review": {"Admin Review Document", "Assigned", "Cancelled", "Rejected"},
    "Admin Review Document": {"Service Team Review", "Cancelled", "Rejected"},
    "Assigned": {"Engineer Visit", "Cancelled", "Rejected"},
    "Engineer Visit": {"Serial Verification Review", "Serial Verified", "Cancelled"},
    "Serial Verification Review": {"Serial Verified", "Engineer Visit", "Cancelled"},
    "Serial Verified": {"Pending Service Approval", "Service In Progress"},
    "Pending Service Approval": {"Approved for Service", "Rejected"},
    "Approved for Service": {"Service In Progress", "Cancelled"},
    "Service In Progress": {"Service Completed", "Cancelled"},
    "Service Completed": {"Payment Requested", "Closed"},
    "Completion Pending Approval": {"Service Completed", "Approved for Service", "Cancelled"},
    "Payment Requested": {"Payment Completed", "Closed"},
    "Payment Completed": {"Closed"},
    "Closed": set(),
    "Rejected": {"Assigned", "Cancelled"},
    "Cancelled": set(),
}

SERVICE_DELETE_LOCKED_STATUSES = {
    "Completion Pending Approval",
    "Service Completed",
    "Payment Requested",
    "Payment Completed",
    "Closed",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _role(user: User) -> str:
    return canonical_role_key(user.role)


def _is_service_team(user: User) -> bool:
    return is_service_team(user)


def _is_call_center(user: User) -> bool:
    return _role(user) in {"callcenter", "call center", "admin", "incool", "indcool service", "indcool_service", "sub_admin"}
def _is_workflow_admin(user: User) -> bool:
    return _role(user) in {"admin", "incool", "indcool", "service", "indcool service", "indcool_service", "sub_admin"}


def _is_engineer(user: User) -> bool:
    return _role(user) == "engineer"


def _is_vendor(user: User) -> bool:
    return _role(user) == "vendor"


def _resolve_linked_complaint_from_service(db: Session, service: ServiceRequest, user: User, remark: str | None = None) -> None:
    if not service.complaint_id or service.status not in {"Payment Completed", "Closed"}:
        return
    complaint = db.get(Complaint, service.complaint_id)
    if complaint is None or complaint.status == "Resolved":
        return

    old_status = complaint.status
    complaint.status = "Resolved"
    complaint.status_date = _now()
    complaint.remark = remark or f"Auto resolved after service request {service.request_no} reached {service.status}."
    db.add(ComplaintStatusLog(
        complaint_id=complaint.id,
        old_status=old_status,
        new_status="Resolved",
        changed_by=user.id,
        remark=complaint.remark,
        action_taken="Service Request Completed",
    ))


def _generate_request_no() -> str:
    return f"SRV_{int(time.time() * 1000)}"


def _generate_access_token() -> str:
    return secrets.token_urlsafe(24)


def _json_load(value: str | None, fallback):
    if not value:
        return fallback
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return fallback


def _json_dump(value) -> str | None:
    if value in (None, "", [], {}):
        return None
    return json.dumps(value)


def _user_name(db: Session, user_id: int | None) -> str | None:
    if not user_id:
        return None
    user = db.get(User, user_id)
    return user.name if user else None


def _vendor_name(db: Session, vendor_id: int | None) -> str | None:
    if not vendor_id:
        return None
    vendor = db.get(Vendor, vendor_id)
    return vendor.name_of_firm if vendor else None


def _active_vendor_for_user(db: Session, user: User) -> Vendor | None:
    if not _is_vendor(user):
        return None
    return db.scalar(select(Vendor).where(Vendor.email == user.email))


def _engineer_assigned_service_ids(db: Session, engineer_id: int):
    return select(ServiceRequestUnit.service_request_id).where(
        ServiceRequestUnit.assigned_engineer_id == engineer_id
    ).distinct()


_SERVICE_PAYMENT_STAGE_ROLES = {"accounts", "audit"}


def _service_visible_to_user(db: Session, service: ServiceRequest, user: User) -> bool:
    if canonical_role_key(user.role) in _SERVICE_PAYMENT_STAGE_ROLES:
        return True
    if _is_call_center(user):
        return True
    if is_service_operations_member(user):
        if can_view_all_service_requests(user):
            return True
        if is_service_desk_user(user):
            return service.assigned_service_user_id == user.id
        return False
    if _is_engineer(user):
        if service.assigned_engineer_id == user.id:
            return True
        if engineer_has_unit_assignment(db, service.id, user.id):
            return True
        if service.complaint_id:
            complaint = db.get(Complaint, service.complaint_id)
            return complaint is not None and complaint.assigned_engineer == user.id
        return False
    if _is_vendor(user):
        vendor = _active_vendor_for_user(db, user)
        return vendor is not None and service.assigned_vendor_id == vendor.id
    return False


def _engineer_can_work_on_service(db: Session, service: ServiceRequest, user: User) -> bool:
    if service.assigned_engineer_id == user.id:
        return True
    return engineer_has_unit_assignment(db, service.id, user.id)


def _load_visible_service(db: Session, service_id: int, user: User) -> ServiceRequest:
    service = db.get(ServiceRequest, service_id)
    if service is None or service.deleted_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Service request not found")
    if not _service_visible_to_user(db, service, user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Service request not found")
    return service


def _require_service_team_work(user: User, service: ServiceRequest) -> None:
    if not is_service_operations_member(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot perform this action")
    if not service_operations_can_work(service, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This service request is not assigned to you")


def _require_active_service_desk_user(db: Session, user_id: int) -> User:
    target = db.get(User, user_id)
    if target is None or target.deleted_at is not None or not target.is_active:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Selected service user is not active")
    if role_key(target.role) not in SERVICE_DESK_ROLES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Selected user must have the Service role")
    return target


def _count_service_documents(db: Session, service_id: int) -> int:
    return db.scalar(select(func.count()).select_from(ServiceDocument).where(ServiceDocument.service_request_id == service_id)) or 0


def _count_unread_notifications(db: Session, user: User) -> int:
    if not _is_service_team(user):
        return 0
    return db.scalar(
        select(func.count()).select_from(ServiceNotification).where(
            ServiceNotification.recipient_user_id == user.id,
            ServiceNotification.is_read == False,
        )
    ) or 0


def _find_order_item_by_serial(db: Session, serial_no: str) -> OrderItem | None:
    return _find_order_item_by_serial_global(db, serial_no)


def _apply_customer_serial_to_service(db: Session, service: ServiceRequest, serial_no: str) -> None:
    normalized = (serial_no or "").strip()
    if not normalized:
        return
    item = find_customer_order_item_by_serial(db, service, normalized)
    if item is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Serial number was not found on any order for this customer.",
        )
    order = db.get(Order, item.order_id)
    service.serial_no = normalized
    service.order_item_id = item.id
    if order is not None:
        service.order_id = order.id
    context = _derive_service_context(db, item)
    service.warranty_status = context["warranty_status"]
    service.service_type = context["service_type"]


def _add_years(base_date: date | None, years: int | None) -> date | None:
    if base_date is None or years is None:
        return None
    try:
        return base_date.replace(year=base_date.year + years)
    except ValueError:
        return base_date.replace(month=2, day=28, year=base_date.year + years)


def _derive_service_context(db: Session, item: OrderItem | None):
    if item is None:
        return {"warranty_status": None, "service_type": None, "order": None}
    order = db.get(Order, item.order_id) if item.order_id else None
    warranty_base = None
    if order is not None:
        warranty_base = order.actual_delivery_date or order.expected_delivery_date or order.order_date
    machine_warranty_date = _add_years(warranty_base, item.machine_warranty_years)
    today = date.today()
    in_warranty = machine_warranty_date is not None and today <= machine_warranty_date
    warranty_status = "IN WARRANTY" if in_warranty else "OUT OF WARRANTY"
    if item.free_service_count and item.service_consume_count < item.free_service_count:
        service_type = "Free Service"
    elif in_warranty:
        service_type = "Warranty Service"
    else:
        service_type = "Paid Service"
    return {
        "warranty_status": warranty_status,
        "service_type": service_type,
        "order": order,
        "warranty_base": warranty_base,
        "pcb_warranty_date": _add_years(warranty_base, item.pcb_warranty_years),
        "component_warranty_date": _add_years(warranty_base, item.component_warranty_years),
        "machine_warranty_date": machine_warranty_date,
    }


def _required_documents(db: Session, service_type: str | None, warranty_status: str | None, query_type: str | None) -> list[str]:
    stmt = select(ServiceDocumentRule).where(ServiceDocumentRule.is_active == True, ServiceDocumentRule.is_required == True)
    rules = db.scalars(stmt).all()
    docs: list[str] = []
    for rule in rules:
        if rule.service_type and rule.service_type != service_type:
            continue
        if rule.warranty_status and rule.warranty_status != warranty_status:
            continue
        if rule.query_type and rule.query_type != query_type:
            continue
        docs.append(rule.document_type)
    if not docs and service_type in {"Warranty Service", "Paid Service"}:
        docs = ["Invoice Copy"]
        if service_type == "Warranty Service":
            docs.append("Warranty Proof")
    return docs


def _customer_document_types(db: Session, service: ServiceRequest) -> list[str]:
    return customer_document_types(db, service)


def _ensure_order_workflow_unlocked(db: Session, service: ServiceRequest) -> None:
    if order_workflow_unlocked(db, service):
        return
    if service.status == "Admin Review Document":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Approve customer documents before verifying the order or assigning units.",
        )
    raise HTTPException(
        status.HTTP_400_BAD_REQUEST,
        "Customer documents must be uploaded and approved before order verification or unit assignment.",
    )


def _mark_service_notifications_read(db: Session, service: ServiceRequest, user: User) -> None:
    if not _is_service_team(user):
        return
    rows = db.scalars(
        select(ServiceNotification).where(
            ServiceNotification.service_request_id == service.id,
            ServiceNotification.recipient_user_id == user.id,
            ServiceNotification.is_read == False,
        )
    ).all()
    if not rows:
        return
    when = _now()
    for row in rows:
        row.is_read = True
        row.read_at = when


def _notify_service_team(db: Session, service: ServiceRequest, title: str, message: str, notification_type: str) -> None:
    sync_service_pending_actions(db, service)


def _validate_customer_document_upload(document_type: str, file: UploadFile) -> None:
    if document_type not in CUSTOMER_DOCUMENT_TYPES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid customer document type")
    filename = (file.filename or "").lower()
    if not any(filename.endswith(ext) for ext in CUSTOMER_DOCUMENT_EXTENSIONS):
        if file.content_type not in CUSTOMER_DOCUMENT_MIME_TYPES:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Only PDF, JPG, JPEG, and PNG files are allowed")


def _send_document_link_email(
    service: ServiceRequest,
    upload_url: str,
    required_documents: list[str] | None = None,
    extra_email: str | None = None,
) -> None:
    seen = set()
    for email in [service.customer_email, extra_email]:
        email = (email or "").strip()
        if not email or email.lower() in seen:
            continue
        seen.add(email.lower())
        send_document_upload_link_email(
            to=email,
            customer_name=service.customer_name,
            ticket_id=service.request_no,
            upload_url=upload_url,
            required_documents=required_documents,
        )


def _log_status(
    db: Session,
    service: ServiceRequest,
    *,
    action: str,
    user: User,
    old_status: str | None,
    new_status: str | None,
    remarks: str | None = None,
    metadata: dict | None = None,
):
    log = ServiceStatusLog(
        service_request_id=service.id,
        action=action,
        old_status=old_status,
        new_status=new_status,
        performed_by=user.id,
        performed_role=user.role,
        remarks=remarks,
        metadata_json=_json_dump(metadata),
        created_at=_now(),
    )
    db.add(log)
    db.flush()
    from app.services.pending_action_sync import sync_service_pending_actions

    sync_service_pending_actions(db, service)


def _clear_service_field_assignment_for_rejection(db: Session, service: ServiceRequest) -> None:
    service.assigned_engineer_id = None
    service.assigned_vendor_id = None
    clear_completion_code(service)
    db.query(ServiceAssignment).filter(
        ServiceAssignment.service_request_id == service.id,
        ServiceAssignment.is_active == True,
    ).update({ServiceAssignment.is_active: False}, synchronize_session=False)
    if service.complaint_id:
        complaint = db.get(Complaint, service.complaint_id)
        if complaint is not None and complaint.deleted_at is None:
            complaint.assigned_engineer = None


def _write_service_summary_to_serial_history(
    db: Session,
    service: ServiceRequest,
    completion: ServiceCompletion,
    user: User,
) -> None:
    write_service_completion_serial_history(
        db,
        service,
        completion,
        performed_by_user_id=user.id,
        performed_by_name=user.name,
    )


def _enforce_transition(current: str, new_status: str):
    if new_status not in SERVICE_STATUSES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid status")
    if new_status == current:
        return
    allowed = SERVICE_STATUS_FLOW.get(current, set())
    if new_status not in allowed:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Status transition from '{current}' to '{new_status}' is not allowed")


def _doc_out(db: Session, row: ServiceDocument) -> ServiceDocumentOut:
    return ServiceDocumentOut(
        id=row.id,
        document_type=row.document_type,
        file_path=to_public_upload_path(row.file_path) or row.file_path,
        uploaded_by_type=row.uploaded_by_type,
        uploaded_by_user_id=row.uploaded_by_user_id,
        uploaded_by_customer_name=row.uploaded_by_customer_name,
        status=row.status,
        reviewed_by=row.reviewed_by,
        reviewed_by_name=_user_name(db, row.reviewed_by),
        reviewed_at=row.reviewed_at,
        review_remarks=row.review_remarks,
        uploaded_at=row.uploaded_at,
    )


def _assignment_out(db: Session, row: ServiceAssignment) -> ServiceAssignmentOut:
    return ServiceAssignmentOut(
        id=row.id,
        assignee_type=row.assignee_type,
        assignee_user_id=row.assignee_user_id,
        assignee_user_name=_user_name(db, row.assignee_user_id),
        assignee_vendor_id=row.assignee_vendor_id,
        assignee_vendor_name=_vendor_name(db, row.assignee_vendor_id),
        assigned_by=row.assigned_by,
        assigned_by_name=_user_name(db, row.assigned_by),
        assigned_at=row.assigned_at,
        remarks=row.remarks,
        is_active=row.is_active,
    )


def _observation_out(db: Session, row: ServiceObservation) -> ServiceObservationOut:
    return ServiceObservationOut(
        id=row.id,
        service_request_unit_id=row.service_request_unit_id,
        submitted_by_user_id=row.submitted_by_user_id,
        submitted_by_name=_user_name(db, row.submitted_by_user_id),
        serial_no=row.serial_no,
        warranty_status=row.warranty_status,
        service_type=row.service_type,
        problem_found=row.problem_found,
        observation=row.observation,
        recommended_action=row.recommended_action,
        parts_required=_json_load(row.parts_required_json, []),
        misc_required=_json_load(row.misc_required_json, []),
        estimated_service_charge=float(row.estimated_service_charge) if row.estimated_service_charge is not None else None,
        estimated_parts_charge=float(row.estimated_parts_charge) if row.estimated_parts_charge is not None else None,
        remarks=row.remarks,
        submitted_at=row.submitted_at,
    )


def _approval_out(db: Session, row: ServiceApproval) -> ServiceApprovalOut:
    return ServiceApprovalOut(
        id=row.id,
        observation_id=row.observation_id,
        decision=row.decision,
        remarks=row.remarks,
        approved_by=row.approved_by,
        approved_by_name=_user_name(db, row.approved_by),
        approved_at=row.approved_at,
    )


def _completion_out(db: Session, row: ServiceCompletion, user: User | None = None) -> ServiceCompletionOut:
    return ServiceCompletionOut(
        id=row.id,
        performed_by_type=row.performed_by_type,
        performed_by_user_id=row.performed_by_user_id,
        performed_by_name=_user_name(db, row.performed_by_user_id),
        performed_by_vendor_id=row.performed_by_vendor_id,
        performed_by_vendor_name=_vendor_name(db, row.performed_by_vendor_id),
        work_performed=row.work_performed,
        parts_replaced=_json_load(row.parts_replaced_json, []),
        service_notes=row.service_notes,
        service_date=row.service_date,
        old_part_serial_no=row.old_part_serial_no,
        new_part_serial_no=row.new_part_serial_no,
        customer_acknowledgement_path=row.customer_acknowledgement_path,
        final_amount=float(row.final_amount) if row.final_amount is not None else None,
        completion_remarks=row.completion_remarks,
        engineer_completion_code=row.engineer_completion_code if can_view_happy_code(user) else None,
        completed_at=row.completed_at,
    )


def _payment_out(db: Session, row: ServicePaymentRequest) -> ServicePaymentRequestOut:
    return ServicePaymentRequestOut(
        id=row.id,
        requested_by_type=row.requested_by_type,
        requested_by_user_id=row.requested_by_user_id,
        requested_by_name=_user_name(db, row.requested_by_user_id),
        requested_by_vendor_id=row.requested_by_vendor_id,
        requested_by_vendor_name=_vendor_name(db, row.requested_by_vendor_id),
        service_type=row.service_type,
        customer_charge_amount=float(row.customer_charge_amount) if row.customer_charge_amount is not None else None,
        settlement_service_amount=float(row.settlement_service_amount) if row.settlement_service_amount is not None else None,
        settlement_parts_amount=float(row.settlement_parts_amount) if row.settlement_parts_amount is not None else None,
        total_requested_amount=float(row.total_requested_amount) if row.total_requested_amount is not None else None,
        payment_type=row.payment_type,
        payment_qr_code_path=row.payment_qr_code_path,
        payment_proof_file_path=to_public_upload_path(row.payment_proof_file_path),
        approved_amount=float(row.approved_amount) if row.approved_amount is not None else None,
        remarks=row.remarks,
        status=row.status,
        approval_status=row.approval_status,
        approval_stage=row.approval_stage,
        approval_stage_label=row.approval_stage_label,
        approval_step=row.approval_step,
        approval_total_steps=row.approval_total_steps,
        next_approver_role=row.next_approver_role,
        processed_at=row.processed_at,
        processed_by_user_id=row.processed_by_user_id,
        processed_by_name=_user_name(db, row.processed_by_user_id),
        payment_transaction_id=row.payment_transaction_id,
        created_at=row.created_at,
    )


def _payment_approval_log_out(db: Session, row: PaymentApprovalLog) -> PaymentApprovalLogOut:
    return PaymentApprovalLogOut(
        id=row.id,
        module=row.module,
        entity_id=row.entity_id,
        service_payment_request_id=row.service_payment_request_id,
        stage_key=row.stage_key,
        stage_label=row.stage_label,
        stage_level=row.stage_level,
        total_stages=row.total_stages,
        decision=row.decision,
        approved_by_user_id=row.approved_by_user_id,
        approved_by_name=_user_name(db, row.approved_by_user_id),
        approver_role=row.approver_role,
        remarks=row.remarks,
        created_at=row.created_at,
    )


def _distinct_order_email(order: Order | None, primary_email: str | None) -> str | None:
    """The order's buyer email, but only when it's set and differs from the request's own email —
    so the UI shows it as a second address rather than repeating the same one."""
    if order is None or not order.customer_email:
        return None
    if (primary_email or "").strip().lower() == order.customer_email.strip().lower():
        return None
    return order.customer_email


def _hydrate_service(db: Session, service: ServiceRequest, user: User | None = None) -> ServiceOut:
    order = db.get(Order, service.order_id) if service.order_id else None
    order_item = db.get(OrderItem, service.order_item_id) if service.order_item_id else None
    serial_context = _derive_service_context(db, order_item) if order_item else {}
    documents = db.scalars(select(ServiceDocument).where(ServiceDocument.service_request_id == service.id).order_by(desc(ServiceDocument.uploaded_at))).all()
    assignments = db.scalars(select(ServiceAssignment).where(ServiceAssignment.service_request_id == service.id).order_by(desc(ServiceAssignment.assigned_at))).all()
    observations = db.scalars(select(ServiceObservation).where(ServiceObservation.service_request_id == service.id).order_by(desc(ServiceObservation.submitted_at))).all()
    approvals = db.scalars(select(ServiceApproval).where(ServiceApproval.service_request_id == service.id).order_by(desc(ServiceApproval.approved_at))).all()
    completions = db.scalars(select(ServiceCompletion).where(ServiceCompletion.service_request_id == service.id).order_by(desc(ServiceCompletion.completed_at))).all()
    payment_requests = db.scalars(select(ServicePaymentRequest).where(ServicePaymentRequest.service_request_id == service.id).order_by(desc(ServicePaymentRequest.created_at))).all()
    payment_approval_logs = db.scalars(
        select(PaymentApprovalLog)
        .where(PaymentApprovalLog.module == "services", PaymentApprovalLog.entity_id == service.id)
        .order_by(desc(PaymentApprovalLog.created_at))
    ).all()
    complaint = db.get(Complaint, service.complaint_id) if service.complaint_id else None
    return ServiceOut(
        id=service.id,
        request_no=service.request_no,
        request_date=service.request_date,
        query_type=service.query_type,
        customer_name=service.customer_name,
        customer_mobile=service.customer_mobile,
        customer_email=service.customer_email,
        customer_address=service.customer_address,
        pincode=service.pincode,
        state=service.state,
        district=service.district,
        model_details=service.model_details,
        problem_description=service.problem_description,
        additional_remarks=service.additional_remarks,
        status=service.status,
        status_date=service.status_date,
        source=service.source,
        created_by=service.created_by,
        created_by_name=_user_name(db, service.created_by),
        complaint_id=service.complaint_id,
        complaint_no=complaint.comp_no if complaint else None,
        order_id=service.order_id,
        order_item_id=service.order_item_id,
        order_no=order.order_no if order else None,
        serial_no=service.serial_no,
        pcb_warranty_date=serial_context.get("pcb_warranty_date"),
        component_warranty_date=serial_context.get("component_warranty_date"),
        machine_warranty_date=serial_context.get("machine_warranty_date"),
        service_type=service.service_type,
        warranty_status=service.warranty_status,
        assigned_engineer_id=service.assigned_engineer_id,
        assigned_engineer_name=_user_name(db, service.assigned_engineer_id),
        assigned_service_user_id=service.assigned_service_user_id,
        assigned_service_user_name=_user_name(db, service.assigned_service_user_id),
        assigned_vendor_id=service.assigned_vendor_id,
        assigned_vendor_name=_vendor_name(db, service.assigned_vendor_id),
        requires_documents=service.requires_documents,
        ask_for_documents=service.ask_for_documents,
        document_request_sent_at=service.document_request_sent_at,
        rejected_at=service.rejected_at,
        doc_expires_at=service.doc_expires_at,
        document_access_token=service.document_access_token,
        upload_url=build_public_upload_url(service.document_access_token) if service.document_access_token else None,
        customer_identified_at=service.customer_identified_at,
        approved_at=service.approved_at,
        completed_at=service.completed_at,
        closed_at=service.closed_at,
        completion_code=service.completion_code if can_view_happy_code(user) else None,
        created_at=service.created_at,
        updated_at=service.updated_at,
        documents=[_doc_out(db, row) for row in documents],
        assignments=[_assignment_out(db, row) for row in assignments],
        observations=[_observation_out(db, row) for row in observations],
        approvals=[_approval_out(db, row) for row in approvals],
        completions=[_completion_out(db, row, user=user) for row in completions],
        payment_requests=[_payment_out(db, row) for row in payment_requests],
        payment_approval_history=[_payment_approval_log_out(db, row) for row in payment_approval_logs],
        order_items=[ServiceOrderItemSummary(**row) for row in build_order_item_summaries(db, service.id)],
        # an engineer is sent only the units given to them, not other engineers' units or unassigned ones
        units=[ServiceRequestUnitOut(**row) for row in build_unit_rows(db, service.id, engineer_id=user.id if user is not None and _is_engineer(user) else None, user=user)],
        required_document_types=customer_document_types(db, service),
        customer_documents_approved=customer_documents_approved(db, service),
        email_bounced=bounce_info(db, service.customer_email)[0],
        email_bounce_reason=bounce_info(db, service.customer_email)[1],
        order_email=_distinct_order_email(order, service.customer_email),
        order_email_bounced=bounce_info(db, _distinct_order_email(order, service.customer_email))[0] if _distinct_order_email(order, service.customer_email) else False,
        order_email_bounce_reason=bounce_info(db, _distinct_order_email(order, service.customer_email))[1] if _distinct_order_email(order, service.customer_email) else None,
    )


@router.get("/summary", response_model=ServiceSummary)
def service_summary(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    stmt = select(ServiceRequest).where(ServiceRequest.deleted_at.is_(None))
    if _is_engineer(user):
        stmt = stmt.where(engineer_visible_service_filter(user.id))
    elif is_service_desk_user(user):
        stmt = stmt.where(ServiceRequest.assigned_service_user_id == user.id)
    elif _is_vendor(user):
        vendor = _active_vendor_for_user(db, user)
        if vendor is None:
            return ServiceSummary(new_requests=0, unassigned=0, assigned=0, pending_observation=0, pending_approval=0, completion_pending_approval=0, approved=0, in_progress=0, payment_pending=0, completed=0, closed=0, unread_notifications=0)
        stmt = stmt.where(ServiceRequest.assigned_vendor_id == vendor.id)
    def cnt(status_value: str) -> int:
        return db.scalar(select(func.count()).select_from(stmt.where(ServiceRequest.status == status_value).subquery())) or 0
    unassigned_stmt = select(func.count()).select_from(
        select(ServiceRequest).where(
            ServiceRequest.deleted_at.is_(None),
            ServiceRequest.assigned_engineer_id.is_(None),
            ServiceRequest.assigned_vendor_id.is_(None),
        ).subquery()
    )
    if _is_engineer(user) or _is_vendor(user) or is_service_desk_user(user):
        unassigned = 0
    else:
        unassigned = db.scalar(unassigned_stmt) or 0
    return ServiceSummary(
        new_requests=cnt("New"),
        unassigned=unassigned,
        assigned=cnt("Assigned"),
        pending_observation=cnt("Engineer Visit"),
        pending_approval=cnt("Pending Service Approval"),
        completion_pending_approval=cnt("Completion Pending Approval"),
        approved=cnt("Approved for Service"),
        in_progress=cnt("Service In Progress"),
        payment_pending=cnt("Payment Requested"),
        completed=cnt("Service Completed"),
        closed=cnt("Closed"),
        unread_notifications=_count_unread_notifications(db, user),
    )


def _returned_info(db: Session, rows) -> dict[int, tuple[str | None, str | None, datetime | None]]:
    """For requests a service user handed back and nobody has picked up yet: (who returned it, why, when)."""
    ids = [r.id for r in rows if r.assigned_service_user_id is None and r.status == "Service Team Review"]
    if not ids:
        return {}
    logs = db.scalars(
        select(ServiceStatusLog)
        .where(ServiceStatusLog.service_request_id.in_(ids), ServiceStatusLog.action == "Returned to Service Manager")
        .order_by(ServiceStatusLog.id)
    ).all()
    latest = {log.service_request_id: log for log in logs}
    return {sid: (_user_name(db, log.performed_by), (log.remarks or "").strip() or None, log.created_at) for sid, log in latest.items()}


@router.get("", response_model=ServiceListResponse)
def list_services(
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=200),
    search: str | None = None,
    id: int | None = None,
    request_no: str | None = None,
    customer_name: str | None = None,
    mobile: str | None = None,
    email: str | None = None,
    serial: str | None = None,
    status_filter: str | None = Query(None, alias="status"),
    status_in: str | None = Query(None, description="Comma-separated statuses, OR'd together"),
    service_type: str | None = None,
    engineer_id: int | None = None,
    vendor_id: int | None = None,
    service_user_id: int | None = None,
    service_user_unassigned: bool = False,
    returned: bool = False,
    date_from: date | None = None,
    date_to: date | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    stmt = select(ServiceRequest).where(ServiceRequest.deleted_at.is_(None))
    if _is_engineer(user):
        stmt = stmt.where(engineer_visible_service_filter(user.id))
    elif is_service_desk_user(user):
        stmt = stmt.where(ServiceRequest.assigned_service_user_id == user.id)
    elif not (_is_service_team(user) or _is_call_center(user)):
        return ServiceListResponse(items=[], total=0, page=page, per_page=per_page)
    if status_filter:
        stmt = stmt.where(ServiceRequest.status == status_filter)
    if status_in:
        values = [s.strip() for s in status_in.split(",") if s.strip()]
        if values:
            stmt = stmt.where(ServiceRequest.status.in_(values))
    if service_type:
        stmt = stmt.where(ServiceRequest.service_type == service_type)
    if engineer_id:
        stmt = stmt.where(ServiceRequest.assigned_engineer_id == engineer_id)
    if vendor_id:
        stmt = stmt.where(ServiceRequest.assigned_vendor_id == vendor_id)
    if can_view_all_service_requests(user):
        if service_user_unassigned:
            stmt = stmt.where(ServiceRequest.assigned_service_user_id.is_(None))
        elif service_user_id is not None:
            stmt = stmt.where(ServiceRequest.assigned_service_user_id == service_user_id)
    if returned and can_view_all_service_requests(user):
        # Handed back by a service user and still waiting for the manager to give it to someone.
        stmt = stmt.where(
            ServiceRequest.assigned_service_user_id.is_(None),
            ServiceRequest.status == "Service Team Review",
            exists().where(ServiceStatusLog.service_request_id == ServiceRequest.id, ServiceStatusLog.action == "Returned to Service Manager"),
        )
    if id is not None:
        # an exact ID is found whatever the dates say
        stmt = stmt.where(ServiceRequest.id == id)
    else:
        if date_from:
            stmt = stmt.where(ServiceRequest.request_date >= date_from)
        if date_to:
            stmt = stmt.where(ServiceRequest.request_date <= date_to)
    if request_no and request_no.strip():
        stmt = stmt.where(ServiceRequest.request_no.ilike(f"%{request_no.strip()}%"))
    if customer_name and customer_name.strip():
        like_name = f"%{customer_name.strip()}%"
        stmt = stmt.where(or_(
            ServiceRequest.customer_name.ilike(like_name),
            ServiceRequest.customer_email.ilike(like_name),
            ServiceRequest.complaint_id.in_(select(Complaint.id).where(Complaint.customer_name.ilike(like_name))),
            ServiceRequest.order_id.in_(select(Order.id).where(Order.customer_name.ilike(like_name))),
        ))
    if mobile and mobile.strip():
        # the number as typed (spaces, +91...), on the request itself or on its complaint or order
        on_request = mobile_matches(ServiceRequest.customer_mobile, mobile)
        if on_request is None:
            stmt = stmt.where(ServiceRequest.customer_mobile.ilike(f"%{mobile.strip()}%"))
        else:
            stmt = stmt.where(or_(
                on_request,
                ServiceRequest.complaint_id.in_(select(Complaint.id).where(mobile_matches(Complaint.customer_mobile, mobile))),
                ServiceRequest.order_id.in_(select(Order.id).where(mobile_matches(Order.customer_contact, mobile))),
            ))
    if email and email.strip():
        like_email = f"%{email.strip()}%"
        stmt = stmt.where(or_(
            ServiceRequest.customer_email.ilike(like_email),
            ServiceRequest.complaint_id.in_(select(Complaint.id).where(Complaint.customer_email.ilike(like_email))),
            ServiceRequest.order_id.in_(select(Order.id).where(Order.customer_email.ilike(like_email))),
        ))
    if serial and serial.strip():
        stmt = stmt.where(ServiceRequest.serial_no.ilike(f"%{serial.strip()}%"))
    if search:
        like = f"%{search.strip()}%"
        by_id = [ServiceRequest.id == int(search.strip())] if search.strip().isdigit() and len(search.strip()) < 10 else []
        stmt = stmt.where(
            or_(
                *by_id,
                ServiceRequest.request_no.ilike(like),
                ServiceRequest.customer_name.ilike(like),
                ServiceRequest.customer_mobile.ilike(like),
                *([mobile_matches(ServiceRequest.customer_mobile, search)] if mobile_matches(ServiceRequest.customer_mobile, search) is not None else []),
                ServiceRequest.customer_email.ilike(like),
                ServiceRequest.serial_no.ilike(like),
            )
        )
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(desc(ServiceRequest.created_at)).offset((page - 1) * per_page).limit(per_page)).all()
    items: list[ServiceListItem] = []
    flagged = bounced_map(db, [r.customer_email for r in rows])
    returned_info = _returned_info(db, rows)
    for row in rows:
        order = db.get(Order, row.order_id) if row.order_id else None
        complaint = db.get(Complaint, row.complaint_id) if row.complaint_id else None
        items.append(
            ServiceListItem(
                id=row.id,
                request_no=row.request_no,
                request_date=row.request_date,
                customer_name=row.customer_name,
                customer_mobile=row.customer_mobile,
                order_no=order.order_no if order else None,
                serial_no=row.serial_no,
                status=row.status,
                service_type=row.service_type,
                warranty_status=row.warranty_status,
                assigned_engineer_name=_user_name(db, row.assigned_engineer_id),
                assigned_service_user_name=_user_name(db, row.assigned_service_user_id),
                assigned_vendor_name=_vendor_name(db, row.assigned_vendor_id),
                requires_documents=row.requires_documents,
                document_count=_count_service_documents(db, row.id),
                complaint_id=row.complaint_id,
                complaint_no=complaint.comp_no if complaint else None,
                created_at=row.created_at,
                email_bounced=(row.customer_email or "").strip().lower() in flagged,
                email_bounce_reason=flagged.get((row.customer_email or "").strip().lower()),
                returned_by_name=returned_info.get(row.id, (None, None, None))[0],
                returned_reason=returned_info.get(row.id, (None, None, None))[1],
                returned_at=returned_info.get(row.id, (None, None, None))[2],
            )
        )
    return ServiceListResponse(items=items, total=total, page=page, per_page=per_page)


def _queue_service_request_acknowledgment_email(background_tasks: BackgroundTasks, service: ServiceRequest) -> None:
    if not service.customer_email:
        return
    background_tasks.add_task(
        send_service_request_acknowledgment_email,
        service.customer_email,
        service.request_no,
    )


@router.post("", response_model=ServiceOut, status_code=status.HTTP_201_CREATED)
def create_service(
    body: ServiceCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not _is_call_center(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot create service requests")
    service = ServiceRequest(
        request_no=_generate_request_no(),
        request_date=body.request_date or date.today(),
        query_type=body.query_type,
        customer_name=body.customer_name,
        customer_mobile=body.customer_mobile,
        customer_email=body.customer_email,
        customer_address=body.customer_address,
        pincode=body.pincode,
        state=body.state,
        district=body.district,
        model_details=body.model_details,
        problem_description=body.problem_description,
        additional_remarks=body.additional_remarks,
        status="New",
        status_date=_now(),
        source="callcenter",
        created_by=user.id,
        document_access_token=_generate_access_token(),
    )
    docs = _required_documents(db, service.service_type, service.warranty_status, service.query_type)
    service.requires_documents = bool(docs)
    service.ask_for_documents = bool(docs)
    if docs:
        service.document_request_sent_at = _now()
    db.add(service)
    db.flush()
    _log_status(db, service, action="Request Created", user=user, old_status=None, new_status="New", remarks=body.additional_remarks, metadata={"requested_documents": docs})
    db.commit()
    db.refresh(service)
    _queue_service_request_acknowledgment_email(background_tasks, service)
    return _hydrate_service(db, service, user=user)


@router.get("/lookup/engineers")
def engineer_lookup(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not (_is_service_team(user) or _is_call_center(user)):
        return []
    rows = db.scalars(select(User).where(User.deleted_at.is_(None), User.is_active == True, engineer_role_filter(User.role)).order_by(User.name)).all()
    return [{"id": row.id, "name": row.name, "email": row.email, "phone": row.phone} for row in rows]


@router.get("/lookup/vendors")
def vendor_lookup(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not (_is_service_team(user) or _is_call_center(user)):
        return []
    rows = db.scalars(select(Vendor).where(Vendor.deleted_at.is_(None), Vendor.is_active == True).order_by(Vendor.name_of_firm)).all()
    return [
        {
            "id": row.id,
            "name": row.name_of_firm,
            "email": row.email,
            "phone": row.contact_mobile,
            "vendor_type": row.vendor_type,
        }
        for row in rows
    ]


@router.get("/customers/search")
def customer_search(
    mobile: str | None = None,
    name: str | None = None,
    order_no: str | None = None,
    serial: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not (_is_service_team(user) or _is_call_center(user)):
        return []
    seen: set[tuple] = set()
    results: list[dict] = []

    def add_result(payload: dict) -> None:
        key = (
            (payload.get("customer_name") or "").strip().lower(),
            (payload.get("customer_mobile") or "").strip(),
            payload.get("order_id"),
        )
        if key in seen:
            return
        seen.add(key)
        results.append(payload)

    stmt = select(Order).where(Order.deleted_at.is_(None))
    order_terms = []
    if mobile and mobile.strip():
        order_terms.append(Order.customer_contact.ilike(f"%{mobile.strip()}%"))
    if name and name.strip():
        order_terms.append(Order.customer_name.ilike(f"%{name.strip()}%"))
    if order_no and order_no.strip():
        order_terms.append(Order.order_no.ilike(f"%{order_no.strip()}%"))
    if serial and serial.strip():
        serial_term = f"%{serial.strip()}%"
        order_terms.append(
            exists(
                select(OrderItem.id).where(
                    OrderItem.order_id == Order.id,
                    or_(
                        OrderItem.serial_no.ilike(serial_term),
                        OrderItem.serial_no_2.ilike(serial_term),
                    ),
                )
            )
        )
    if order_terms:
        stmt = stmt.where(or_(*order_terms))
    rows = db.scalars(stmt.order_by(desc(Order.created_at)).limit(20)).all()
    for row in rows:
        add_result({
            "order_id": row.id,
            "order_no": row.order_no,
            "customer_name": row.customer_name,
            "customer_mobile": row.customer_contact,
            "customer_email": row.customer_email,
            "customer_address": row.customer_address,
            "source_type": "order",
        })

    complaint_stmt = select(Complaint).where(Complaint.deleted_at.is_(None))
    complaint_terms = []
    if mobile and mobile.strip():
        complaint_terms.append(Complaint.customer_mobile.ilike(f"%{mobile.strip()}%"))
    if name and name.strip():
        complaint_terms.append(Complaint.customer_name.ilike(f"%{name.strip()}%"))
    if complaint_terms:
        complaint_stmt = complaint_stmt.where(or_(*complaint_terms))
    complaint_rows = db.scalars(complaint_stmt.order_by(desc(Complaint.created_at)).limit(20)).all()
    for row in complaint_rows:
        add_result({
            "order_id": None,
            "order_no": None,
            "customer_name": row.customer_name,
            "customer_mobile": row.customer_mobile,
            "customer_email": row.customer_email,
            "customer_address": row.customer_address,
            "source_type": "complaint",
        })
    return results[:20]


@router.get("/my-assigned-units", response_model=list[EngineerAssignedUnitGroup])
def my_assigned_units(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not _is_engineer(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only engineers can view assigned units")
    return [EngineerAssignedUnitGroup(**group) for group in build_engineer_unit_groups(db, user.id)]


@router.get("/my-payments", response_model=MyPaymentsOut)
def my_payments(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Every payment this engineer has raised (whole-service or per-serial), with a plain
    Awaiting approval / Payment received / Rejected status -- the engineer's own payment history,
    separate from the multi-stage approval detail only the approving roles need to see."""
    if not _is_engineer(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only engineers can view their own payments")

    rows = db.execute(
        select(ServicePaymentRequest, ServiceRequest.request_no, ServiceRequest.customer_name)
        .join(ServiceRequest, ServiceRequest.id == ServicePaymentRequest.service_request_id)
        .where(
            ServicePaymentRequest.requested_by_type == "engineer",
            ServicePaymentRequest.requested_by_user_id == user.id,
        )
        .order_by(desc(ServicePaymentRequest.created_at))
    ).all()

    now = _now()
    items: list[MyPaymentRequestItem] = []
    raised_this_month = 0.0
    received_this_month = 0.0
    awaiting_approval = 0.0
    for payment, request_no, customer_name in rows:
        amount = float(payment.total_requested_amount or 0)
        if payment.approval_status == "Approved":
            status_label = "Payment received"
        elif payment.approval_status == "Rejected":
            status_label = "Rejected"
        else:
            status_label = "Awaiting approval"
            awaiting_approval += amount
        if payment.created_at and payment.created_at.year == now.year and payment.created_at.month == now.month:
            raised_this_month += amount
        if (
            status_label == "Payment received"
            and payment.processed_at
            and payment.processed_at.year == now.year
            and payment.processed_at.month == now.month
        ):
            received_this_month += float(payment.approved_amount or amount)
        items.append(MyPaymentRequestItem(
            payment_request_id=payment.id,
            service_request_id=payment.service_request_id,
            request_no=request_no,
            customer_name=customer_name,
            amount=amount,
            status_label=status_label,
            stage_label=payment.approval_stage_label,
            requested_at=payment.created_at,
            payment_reference=payment.payment_reference,
            payment_paid_on=payment.payment_paid_on,
        ))

    return MyPaymentsOut(
        summary=MyPaymentsSummary(
            raised_this_month=raised_this_month,
            awaiting_approval=awaiting_approval,
            received_this_month=received_this_month,
        ),
        items=items,
    )


@router.get("/review-units")
def list_review_units(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Every unit this Service Team/Manager/Admin user has (or will) touch in the approval chain, across all
    service requests — the cross-request tracking view that Item Master's Approvals tab gives Parts requests,
    but for the per-serial service-unit approval chain, which otherwise only lives inside each request's own page."""
    is_engineer = canonical_role_key(user.role) == "engineer"
    if not (can_user_forward_at_all(user) or can_user_approve_at_all(user) or is_engineer):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the Service Team, Service Manager, Admin, or the assigned engineer can view this")

    statuses = ["Pending Service Team Review", "Pending Service Approval", "Approved for Service", "Rejected"]
    stmt = (
        select(ServiceRequestUnit, ServiceRequest)
        .join(ServiceRequest, ServiceRequestUnit.service_request_id == ServiceRequest.id)
        .where(ServiceRequestUnit.unit_status.in_(statuses), ServiceRequest.deleted_at.is_(None))
        .order_by(desc(ServiceRequestUnit.updated_at))
    )
    if is_engineer:
        # An engineer only needs to see their own units here, and only the ones sent back to them —
        # the review/approval queue itself is the reviewers' business, not theirs.
        stmt = stmt.where(ServiceRequestUnit.assigned_engineer_id == user.id, ServiceRequestUnit.unit_status == "Rejected")
    elif not can_view_all_service_requests(user):
        if is_service_desk_user(user):
            stmt = stmt.where(ServiceRequest.assigned_service_user_id == user.id)
        else:
            return []

    rows = db.execute(stmt).all()
    unit_ids = [unit.id for unit, _ in rows]
    observations = {o.service_request_unit_id: o for o in db.scalars(
        select(ServiceObservation).where(ServiceObservation.service_request_unit_id.in_(unit_ids))
    )} if unit_ids else {}
    approvals = {a.service_request_unit_id: a for a in db.scalars(
        select(ServiceApproval).where(ServiceApproval.service_request_unit_id.in_(unit_ids))
    )} if unit_ids else {}

    out = []
    for unit, service in rows:
        observation = observations.get(unit.id)
        amount = unit_requested_amount(observation) if observation else 0.0
        approval = approvals.get(unit.id)
        out.append({
            "unit_id": unit.id,
            "service_id": service.id,
            "request_no": service.request_no,
            "serial_no": unit.serial_no,
            "customer_name": service.customer_name,
            "problem_found": observation.problem_found if observation else None,
            "recommended_action": observation.recommended_action if observation else None,
            "requested_total": amount,
            "requires_admin_approval": requires_admin_approval(amount),
            "unit_status": unit.unit_status,
            "decided_by_name": _user_name(db, approval.approved_by) if approval else None,
            "decision_remarks": approval.remarks if approval else None,
            "updated_at": unit.updated_at,
        })
    return out


@router.get("/{service_id}", response_model=ServiceOut)
def get_service(service_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    service = _load_visible_service(db, service_id, user)
    backfill_unit_verification_from_service(db, service)
    backfill_unit_statuses(db, service)
    sync_aggregate_service_status(db, service)
    _mark_service_notifications_read(db, service, user)
    old_status = service.status
    if sync_document_workflow_status(db, service):
        _log_status(
            db,
            service,
            action="Document Workflow Synced",
            user=user,
            old_status=old_status,
            new_status=service.status,
        )
    restore_assigned_placeholder_serials(db, service.id)
    db.commit()
    return _hydrate_service(db, service, user=user)


@router.put("/{service_id}", response_model=ServiceOut)
def update_service(service_id: int, body: ServiceUpdate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    service = _load_visible_service(db, service_id, user)
    if _is_call_center(user) and service.created_by == user.id:
        pass
    elif is_service_operations_member(user):
        _require_service_team_work(user, service)
    else:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot update this service request")
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(service, field, value)
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.delete("/{service_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_service(service_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    service = _load_visible_service(db, service_id, user)
    if not can_manage_service_workflow(db, user, "can_delete"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Service workflow delete permission is required for Admin or Service Manager")
    if service.status in SERVICE_DELETE_LOCKED_STATUSES:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Service request cannot be deleted after completion or payment is started",
        )
    claims = list(db.scalars(select(ShortageClaim.claim_no).where(ShortageClaim.service_request_id == service.id).order_by(ShortageClaim.id)))
    if claims:
        shown = ", ".join(claims[:5]) + (f" and {len(claims) - 5} more" if len(claims) > 5 else "")
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"This service request has {len(claims)} shortage claim(s) ({shown}). Settle or remove the claim(s) first, then delete the request.",
        )
    delete_service_request_graph(db, service)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{service_id}/identify-customer", response_model=ServiceOut)
def identify_customer(service_id: int, body: ServiceIdentifyCustomer, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    service = _load_visible_service(db, service_id, user)
    _require_service_team_work(user, service)
    order = db.get(Order, body.order_id) if body.order_id else None
    item = db.get(OrderItem, body.order_item_id) if body.order_item_id else None
    if item and order is None:
        order = db.get(Order, item.order_id)
    if item and order and item.order_id != order.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Order item does not belong to selected order")
    if order:
        # Customer context only — order is linked when service team runs verify-order (loads units).
        service.customer_name = order.customer_name or service.customer_name
        service.customer_mobile = order.customer_contact or service.customer_mobile
        # Keep the complaint-registration email as primary — fill in from the order only when empty,
        # so it's never lost to the order's own email; notifications send to both when they differ.
        service.customer_email = service.customer_email or order.customer_email
        service.customer_address = order.customer_address or service.customer_address
    elif any([body.customer_name, body.customer_mobile, body.customer_email, body.customer_address]):
        service.customer_name = body.customer_name or service.customer_name
        service.customer_mobile = body.customer_mobile or service.customer_mobile
        service.customer_email = body.customer_email or service.customer_email
        service.customer_address = body.customer_address or service.customer_address
    if item:
        service.order_item_id = item.id
        if not service.serial_no:
            service.serial_no = item.serial_no or item.serial_no_2
        context = _derive_service_context(db, item)
        service.warranty_status = context["warranty_status"]
        service.service_type = context["service_type"]
        docs = _required_documents(db, service.service_type, service.warranty_status, service.query_type)
        service.requires_documents = bool(docs)
        service.ask_for_documents = bool(docs)
    old_status = service.status
    if service.status == "New":
        service.status = "Service Team Review"
        service.status_date = _now()
    service.customer_identified_at = _now()
    _log_status(db, service, action="Customer Identified", user=user, old_status=old_status, new_status=service.status, metadata={"order_id": service.order_id, "order_item_id": service.order_item_id})
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/restart-team-review", response_model=ServiceOut)
def restart_service_team_review(
    service_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not _is_service_team(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Indcool Service can restart service team review")
    if service.status != "Service Team Review":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Restart is only available while the request is in Service Team Review",
        )
    if not customer_documents_approved(db, service):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Approve all required customer documents before restarting this step",
        )
    old_status = service.status
    on_enter_service_team_review(db, service)
    service.status = "Service Team Review"
    service.status_date = _now()
    _log_status(
        db,
        service,
        action="Service Team Review Restarted",
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks="Cleared order verification and assignment; documents kept.",
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/verify-order", response_model=ServiceOut)
def verify_order_for_service_request(
    service_id: int,
    body: ServiceVerifyOrderIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not _is_service_team(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin/Indcool Service can verify orders")
    _ensure_order_workflow_unlocked(db, service)
    if not body.order_id and not body.order_no:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Order number or order id is required")

    old_status = service.status
    order = verify_order_for_service(
        db,
        service,
        order_id=body.order_id,
        order_no=body.order_no,
        serial_no=body.serial_no,
    )
    if service.order_item_id:
        item = db.get(OrderItem, service.order_item_id)
        if item is not None:
            context = _derive_service_context(db, item)
            service.warranty_status = context["warranty_status"]
            service.service_type = context["service_type"]
    _log_status(
        db,
        service,
        action="Order Verified",
        user=user,
        old_status=old_status,
        new_status=service.status,
        metadata={
            "order_id": order.id,
            "order_no": order.order_no,
            "serial_no": service.serial_no,
        },
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.get("/{service_id}/units", response_model=list[ServiceRequestUnitOut])
def list_service_units(
    service_id: int,
    item_code: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    engineer_filter = user.id if _is_engineer(user) else None
    return [
        ServiceRequestUnitOut(**row)
        for row in build_unit_rows(db, service.id, item_code=item_code, engineer_id=engineer_filter, user=user)
    ]


@router.post("/{service_id}/assign-units", response_model=ServiceOut)
def assign_service_units(
    service_id: int,
    body: ServiceAssignUnitsIn,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not _is_service_team(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin/Indcool Service can assign units")
    _ensure_order_workflow_unlocked(db, service)

    completion_code, should_send_happy_code = issue_completion_code(service)

    units = assign_units_to_engineer(
        db,
        service,
        body.unit_ids,
        body.engineer_id,
        user.id,
        body.remarks,
        body.billing_type,
    )
    order = db.get(Order, service.order_id) if service.order_id else None
    engineer = db.get(User, body.engineer_id)
    unit_rows = build_unit_rows(db, service.id)
    assigned_rows = [row for row in unit_rows if row["id"] in body.unit_ids]
    _log_status(
        db,
        service,
        action="Units Assigned",
        user=user,
        old_status=service.status,
        new_status=service.status,
        remarks=body.remarks,
        metadata={
            "engineer_id": body.engineer_id,
            "unit_ids": body.unit_ids,
            "quantity": len(units),
        },
    )
    db.commit()
    db.refresh(service)

    if engineer and engineer.email:
        background_tasks.add_task(
            send_service_unit_assignment_email,
            to=engineer.email,
            engineer_name=engineer.name,
            request_no=service.request_no,
            order_no=order.order_no if order else None,
            customer_name=service.customer_name,
            customer_address=service.customer_address,
            problem_description=service.problem_description,
            assigned_units=assigned_rows,
        )

    if should_send_happy_code:
        notify_customer_happy_code(
            background_tasks,
            service,
            completion_code=completion_code,
            extra_email=order.customer_email if order else None,
        )

    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/assign-units-by-quantity", response_model=ServiceOut)
def assign_service_units_by_quantity(
    service_id: int,
    body: ServiceAssignUnitsByQuantityIn,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not _is_service_team(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin/Indcool Service can assign units")
    _ensure_order_workflow_unlocked(db, service)

    completion_code, should_send_happy_code = issue_completion_code(service)
    old_status = service.status
    units = assign_units_to_engineer_by_quantity(
        db,
        service,
        item_code=body.item_code,
        quantity=body.quantity,
        engineer_id=body.engineer_id,
        assigned_by_user_id=user.id,
        remarks=body.remarks,
        billing_type=body.billing_type,
    )
    order = db.get(Order, service.order_id) if service.order_id else None
    engineer = db.get(User, body.engineer_id)
    assigned_rows = [
        row for row in build_unit_rows(db, service.id)
        if row["id"] in {unit.id for unit in units}
    ]
    _log_status(
        db,
        service,
        action="Units Assigned By Quantity",
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks=body.remarks,
        metadata={
            "engineer_id": body.engineer_id,
            "item_code": body.item_code,
            "quantity": body.quantity,
            "unit_ids": [unit.id for unit in units],
        },
    )
    db.commit()
    db.refresh(service)

    if engineer and engineer.email:
        background_tasks.add_task(
            send_service_unit_assignment_email,
            to=engineer.email,
            engineer_name=engineer.name,
            request_no=service.request_no,
            order_no=order.order_no if order else None,
            customer_name=service.customer_name,
            customer_address=service.customer_address,
            problem_description=service.problem_description,
            assigned_units=assigned_rows,
        )

    if should_send_happy_code:
        notify_customer_happy_code(
            background_tasks,
            service,
            completion_code=completion_code,
            extra_email=order.customer_email if order else None,
        )

    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/units/add-by-serial", response_model=ServiceOut)
def add_service_unit_by_serial_endpoint(
    service_id: int,
    body: ServiceAddUnitBySerialIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Add an installation-complete serial to this request and assign it to an engineer (bulk visit workflow)."""
    service = _load_visible_service(db, service_id, user)
    _ensure_order_workflow_unlocked(db, service)

    if _is_engineer(user):
        if not _engineer_can_work_on_service(db, service, user):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to you")
        engineer_id = user.id
        assigned_by = user.id
    elif _is_service_team(user):
        engineer_id = body.engineer_id or service.assigned_engineer_id
        if engineer_id is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Select an engineer or assign the service request first")
        assigned_by = user.id
    else:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot add serials to this service request")

    old_status = service.status
    unit = add_service_unit_by_serial(
        db,
        service,
        serial_no=body.serial_no,
        serial_no_2=body.serial_no_2,
        engineer_id=engineer_id,
        assigned_by_user_id=assigned_by,
        unit_id=body.unit_id,
        billing_type=body.billing_type,
        remarks=body.remarks,
    )
    if unit.assigned_engineer_id is None:
        assign_units_to_engineer(
            db,
            service,
            [unit.id],
            engineer_id,
            assigned_by,
            body.remarks,
            body.billing_type,
        )
        db.refresh(unit)
    _log_status(
        db,
        service,
        action="Unit Added By Serial",
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks=body.remarks,
        metadata={"unit_id": unit.id, "target_unit_id": body.unit_id, "serial_no": body.serial_no, "serial_no_2": body.serial_no_2, "engineer_id": engineer_id},
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/assign", response_model=ServiceOut)
def assign_service(
    service_id: int,
    body: ServiceAssignmentIn,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not can_manage_field_assignments(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Service Manager or Admin can assign engineers/vendors")
    active_assignment = db.scalar(
        select(ServiceAssignment)
        .where(ServiceAssignment.service_request_id == service.id, ServiceAssignment.is_active == True)
        .order_by(desc(ServiceAssignment.assigned_at))
    )
    if active_assignment is not None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This request is already assigned. Cancel the current assignment before reassigning.")
    old_status = service.status
    if body.assignee_type == "engineer":
        engineer = db.get(User, body.assignee_id)
        if engineer is None or engineer.deleted_at is not None or not engineer.is_active or _role(engineer) != "engineer":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Selected engineer is not active")
        service.assigned_engineer_id = engineer.id
        service.assigned_vendor_id = None
        completion_code, _ = issue_completion_code(service, regenerate=True)
    else:
        vendor = db.get(Vendor, body.assignee_id)
        if vendor is None or vendor.deleted_at is not None or not vendor.is_active:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Selected vendor is not active")
        service.assigned_vendor_id = vendor.id
        service.assigned_engineer_id = None
        clear_completion_code(service)
    db.query(ServiceAssignment).filter(ServiceAssignment.service_request_id == service.id, ServiceAssignment.is_active == True).update({ServiceAssignment.is_active: False}, synchronize_session=False)
    db.add(
        ServiceAssignment(
            service_request_id=service.id,
            assignee_type=body.assignee_type,
            assignee_user_id=service.assigned_engineer_id if body.assignee_type == "engineer" else None,
            assignee_vendor_id=service.assigned_vendor_id if body.assignee_type == "vendor" else None,
            assigned_by=user.id,
            assigned_at=_now(),
            remarks=body.remarks,
            is_active=True,
        )
    )
    if service.status in {"New", "Service Team Review", "Rejected"}:
        service.status = "Assigned"
        service.status_date = _now()
    _log_status(db, service, action="Assigned", user=user, old_status=old_status, new_status=service.status, remarks=body.remarks, metadata={"assignee_type": body.assignee_type, "assignee_id": body.assignee_id})
    if body.assignee_type == "engineer" and service.complaint_id:
        complaint = db.get(Complaint, service.complaint_id)
        if complaint is not None and complaint.deleted_at is None:
            complaint.assigned_engineer = service.assigned_engineer_id
    db.commit()
    db.refresh(service)
    order = db.get(Order, service.order_id) if service.order_id else None
    if body.assignee_type == "engineer":
        engineer = db.get(User, body.assignee_id)
        if engineer is not None:
            notify_engineer_service_assigned(
                background_tasks,
                engineer=engineer,
                service=service,
                order_no=order.order_no if order else None,
                remarks=body.remarks,
            )
            notify_customer_happy_code(
                background_tasks,
                service,
                completion_code=completion_code,
                extra_email=order.customer_email if order else None,
            )
    else:
        vendor = db.get(Vendor, body.assignee_id)
        if vendor is not None:
            notify_vendor_service_assigned(
                background_tasks,
                vendor=vendor,
                service=service,
                remarks=body.remarks,
            )
    after_service_status_change(background_tasks, db, service, old_status=old_status, remarks=body.remarks)
    return _hydrate_service(db, service, user=user)


@router.get("/lookup/service-users")
def service_user_lookup(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not can_assign_service_desk_user(user):
        return []
    rows = db.scalars(
        select(User)
        .where(
            User.deleted_at.is_(None),
            User.is_active == True,
            func.lower(User.role).in_(list(SERVICE_DESK_ROLES)),
        )
        .order_by(User.name)
    ).all()
    return [{"id": row.id, "name": row.name, "email": row.email, "phone": row.phone} for row in rows]


@router.post("/{service_id}/assign-service-user", response_model=ServiceOut)
def assign_service_desk_user(
    service_id: int,
    body: ServiceDeskUserAssignIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not can_assign_service_desk_user(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin or Service Manager can assign service users")
    if service.status == "Closed":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Closed service requests cannot be assigned to a service user")
    target = _require_active_service_desk_user(db, body.service_user_id)
    unit_items = db.scalars(select(ServiceRequestUnit.order_item_id).where(ServiceRequestUnit.service_request_id == service.id)).all()
    ensure_order_not_assigned_elsewhere(db, service, [service.order_item_id, *unit_items])
    old_status = service.status
    previous_id = service.assigned_service_user_id
    service.assigned_service_user_id = target.id
    if service.status == "New":
        service.status = "Service Team Review"
        service.status_date = _now()
    _log_status(
        db,
        service,
        action="Service User Assigned",
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks=body.remarks,
        metadata={
            "service_user_id": target.id,
            "previous_service_user_id": previous_id,
        },
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


def _notify_service_managers_of_return(db: Session, service: ServiceRequest, user: User, remarks: str | None) -> None:
    """Tell the service managers (and admins) that a service user handed this request back."""
    from app.services.pending_action_service import get_operations_admin_users, notify_users
    managers = list(db.scalars(select(User).where(
        User.is_active.is_(True), User.deleted_at.is_(None), func.lower(func.trim(User.role)).in_(("service_manager", "service manager"))
    )))
    recipients = {u.id: u for u in [*managers, *get_operations_admin_users(db)]}
    why = (remarks or "").strip()
    notify_users(
        db, list(recipients.values()),
        module="services", entity_id=service.id, action_type="returned_service",
        title=f"Service {service.request_no} returned",
        message=f"Returned by {user.name}" + (f": {why[:200]}" if why else "."),
        action_label="Assign again", href=f"/services/{service.id}", entity_status=service.status, occurred_at=_now(),
    )


@router.post("/{service_id}/return-to-service-manager", response_model=ServiceOut)
def return_service_to_manager(
    service_id: int,
    body: ServiceDeskReturnIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not is_service_desk_user(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Service users can return requests to the manager")
    if service.assigned_service_user_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This service request is not assigned to you")
    old_status = service.status
    service.assigned_service_user_id = None
    if service.status not in {"Closed", "Payment Completed"}:
        service.status = "Service Team Review"
        service.status_date = _now()
    _log_status(
        db,
        service,
        action="Returned to Service Manager",
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks=body.remarks,
    )
    _notify_service_managers_of_return(db, service, user, body.remarks)
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/assignment-cancel", response_model=ServiceOut)
def cancel_assignment(service_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    service = _load_visible_service(db, service_id, user)
    vendor = _active_vendor_for_user(db, user) if _is_vendor(user) else None
    if not can_manage_field_assignments(user):
        if _is_engineer(user):
            if not _engineer_can_work_on_service(db, service, user):
                raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to you")
        elif _is_vendor(user):
            if vendor is None or service.assigned_vendor_id != vendor.id:
                raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to your vendor")
        else:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot cancel assignments")

    if service.status in SERVICE_DELETE_LOCKED_STATUSES:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Assignment cannot be cancelled after completion or once payment has started",
        )

    active_assignments = db.scalars(
        select(ServiceAssignment).where(
            ServiceAssignment.service_request_id == service.id,
            ServiceAssignment.is_active == True,
        )
    ).all()
    if not active_assignments and service.assigned_engineer_id is None and service.assigned_vendor_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This request does not have an active assignment")

    for assignment in active_assignments:
        assignment.is_active = False

    old_status = service.status
    service.assigned_engineer_id = None
    service.assigned_vendor_id = None
    clear_completion_code(service)
    service.status = "Service Team Review"
    service.status_date = _now()
    _log_status(
        db,
        service,
        action="Assignment Cancelled",
        user=user,
        old_status=old_status,
        new_status=service.status,
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/units/billing", response_model=ServiceOut)
def set_service_unit_billing(
    service_id: int,
    body: ServiceUnitBillingIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not _is_service_team(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin or Indcool Service can set billing")
    _ensure_order_workflow_unlocked(db, service)

    old_status = service.status
    if body.unit_id is None:
        apply_service_billing_choice(db, service, body.billing_type)
        action = "Service Billing Updated"
        metadata = {"billing_type": body.billing_type}
    else:
        unit = db.get(ServiceRequestUnit, body.unit_id)
        if unit is None or unit.service_request_id != service.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unit not found on this service request")
        if (unit.unit_status or "") in BILLING_LOCKED_UNIT_STATUSES:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Billing cannot be changed after payment is completed or the unit is closed",
            )
        order_item = db.get(OrderItem, unit.order_item_id) if unit.order_item_id else None
        if order_item is None and unit.serial_no:
            order_item = _find_order_item_by_serial(db, unit.serial_no.strip())
        apply_unit_billing_choice(db, unit, body.billing_type, order_item=order_item)
        sync_service_request_from_units(db, service, engineer_id=unit.assigned_engineer_id)
        action = "Unit Billing Updated"
        metadata = {"unit_id": unit.id, "serial_no": unit.serial_no, "billing_type": body.billing_type}

    _log_status(
        db,
        service,
        action=action,
        user=user,
        old_status=old_status,
        new_status=service.status,
        metadata=metadata,
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/verify-serial", response_model=ServiceOut)
def verify_serial(service_id: int, body: ServiceSerialVerifyIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    service = _load_visible_service(db, service_id, user)
    if not (_is_engineer(user) or _is_vendor(user) or _is_service_team(user)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot verify serials")
    if _is_engineer(user) and not _engineer_can_work_on_service(db, service, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to you")
    if _is_vendor(user):
        vendor = _active_vendor_for_user(db, user)
        if vendor is None or service.assigned_vendor_id != vendor.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to your vendor")

    old_status = service.status
    engineer_id = user.id if _is_engineer(user) else None
    work_units = list_work_units(db, service.id, engineer_id=engineer_id)

    if body.unit_id is not None:
        unit = db.get(ServiceRequestUnit, body.unit_id)
        if unit is None or unit.service_request_id != service.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unit not found on this service request")
        verify_unit_serial(
            db,
            service,
            unit,
            user,
            _derive_service_context,
            _find_order_item_by_serial,
            serial_no=body.serial_no,
            serial_no_2=body.serial_no_2,
        )
    elif work_units:
        serial_no = (body.serial_no or "").strip()
        if not serial_no:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Serial number or unit id is required")
        matching = [unit for unit in work_units if serial_matches_unit(unit, serial_no)]
        if not matching:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Serial does not match any of your assigned units")
        verify_unit_serial(
            db,
            service,
            matching[0],
            user,
            _derive_service_context,
            _find_order_item_by_serial,
            serial_no=serial_no,
            serial_no_2=body.serial_no_2,
        )
    else:
        serial_no = (body.serial_no or "").strip()
        if not serial_no:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Serial number is required")
        item = _find_order_item_by_serial(db, serial_no)
        if item is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Serial number not found")
        context = _derive_service_context(db, item)
        order = context["order"]
        service.serial_no = serial_no
        service.order_item_id = item.id
        service.order_id = order.id if order else service.order_id
        service.warranty_status = context["warranty_status"]
        service.service_type = context["service_type"]
        docs = _required_documents(db, service.service_type, service.warranty_status, service.query_type)
        service.requires_documents = bool(docs)
        service.ask_for_documents = bool(docs)
        if service.status in {"Assigned", "Engineer Visit"}:
            service.status = "Serial Verified"
            service.status_date = _now()

    _log_status(
        db,
        service,
        action="Serial Verified",
        user=user,
        old_status=old_status,
        new_status=service.status,
        metadata={"serial_no": body.serial_no, "unit_id": body.unit_id, "service_type": service.service_type, "warranty_status": service.warranty_status},
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/return-serial-mismatch", response_model=ServiceOut)
def return_serial_mismatch(
    service_id: int,
    body: ServiceSerialMismatchReturnIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not _is_engineer(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only engineer can return serial mismatches")
    if not _engineer_can_work_on_service(db, service, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to you")

    unit = db.get(ServiceRequestUnit, body.unit_id)
    if unit is None or unit.service_request_id != service.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unit not found on this service request")
    if unit.assigned_engineer_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This serial is not assigned to you")

    scanned_serial = body.scanned_serial_no.strip()
    if not scanned_serial:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Scanned serial number is required")
    expected_serials = [value for value in (unit.serial_no, unit.serial_no_2) if (value or "").strip()]
    if serial_matches_unit(unit, scanned_serial):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Scanned serial matches this assigned unit. Use Verify serial.")
    if unit.serial_verified_at is not None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Serial is already verified for this unit")

    old_status = service.status
    unit.serial_no = scanned_serial
    unit.serial_no_2 = None
    unit.serial_verified_at = None
    unit.unit_status = "Serial Verification Pending"
    remarks = body.remarks or "Engineer returned request because scanned serial does not match assigned serial."
    unit.remarks = remarks
    sync_service_request_from_units(db, service, engineer_id=user.id)
    _log_status(
        db,
        service,
        action="Serial Mismatch Returned",
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks=remarks,
        metadata={
            "unit_id": unit.id,
            "scanned_serial_no": scanned_serial,
            "expected_serials": expected_serials,
        },
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/serial-verification-review", response_model=ServiceOut)
def review_serial_verification(
    service_id: int,
    body: ServiceSerialReviewIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not _is_service_team(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin or Indcool Service can review serial verification")
    unit = db.get(ServiceRequestUnit, body.unit_id)
    if unit is None or unit.service_request_id != service.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unit not found on this service request")
    if unit.unit_status != "Serial Verification Pending":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This serial is not awaiting verification review")
    decision = body.decision.strip().lower()
    if decision not in {"approve", "reject", "override"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Decision must be Approve, Reject, or Override")
    old_status = service.status
    if decision == "reject":
        unit.serial_verified_at = None
        unit.unit_status = "Assigned"
        action = "Serial Verification Rejected"
    else:
        serial_no = (body.serial_no or unit.serial_no or "").strip()
        serial_no_2 = clean_serial(body.serial_no_2) or clean_serial(unit.serial_no_2)
        if not serial_no:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Serial number is required")

        order_id = service.order_id
        if order_id is None:
            item_row = db.get(ServiceRequestItem, unit.service_request_item_id)
            order_id = item_row.order_id if item_row else None
        if order_id is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Service request must be linked to an order before serial approval")

        template_item = db.get(OrderItem, unit.order_item_id)
        item = _find_order_item_by_serial(db, serial_no)
        if item is None and order_id:
            item = find_order_item_by_serial_on_order(db, order_id, serial_no, serial_no_2)
        if item is None and body.associate_serial_with_order:
            item = associate_serial_with_service_order(
                db,
                order_id=order_id,
                serial_no=serial_no,
                serial_no_2=serial_no_2,
                template_item=template_item,
            )
        elif item is None and decision == "override":
            item = associate_serial_with_service_order(
                db,
                order_id=order_id,
                serial_no=serial_no,
                serial_no_2=serial_no_2,
                template_item=template_item,
            )
        elif item is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Serial number not found in order records. Reject, override with a corrected serial, or associate with order.",
            )

        serial_no_2 = apply_serial_rule(db, item, serial_no_2)
        if decision == "override" and item.order_id == order_id:
            item.serial_no = serial_no
            if serial_no_2:
                item.serial_no_2 = serial_no_2

        context = _derive_service_context(db, item)
        existing_unit = db.scalar(
            select(ServiceRequestUnit).where(
                ServiceRequestUnit.service_request_id == service.id,
                ServiceRequestUnit.order_item_id == item.id,
                ServiceRequestUnit.id != unit.id,
            )
        )
        if existing_unit is not None:
            if existing_unit.assigned_engineer_id is not None:
                raise HTTPException(status.HTTP_409_CONFLICT, "This serial is already assigned on this service request")
            db.delete(existing_unit)
            db.flush()
        unit.serial_no = serial_no
        unit.serial_no_2 = serial_no_2
        unit.order_item_id = item.id
        unit.serial_verified_at = datetime.now(timezone.utc)
        if body.billing_type:
            apply_unit_billing_choice(db, unit, body.billing_type, order_item=item)
        else:
            unit.warranty_status = context["warranty_status"]
            unit.service_type = context["service_type"]
        unit.unit_status = "Serial Verified"
        action = "Serial Verification Approved" if decision == "approve" else "Serial Override Approved"
    unit.remarks = None
    sync_service_request_from_units(db, service, engineer_id=unit.assigned_engineer_id)
    _log_status(
        db,
        service,
        action=action,
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks=body.remarks,
        metadata={"unit_id": unit.id, "serial_no": unit.serial_no, "decision": decision},
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/verify-serials-bulk", response_model=ServiceOut)
def verify_serials_bulk(
    service_id: int,
    body: ServiceBulkSerialVerifyIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not (_is_engineer(user) or _is_vendor(user) or _is_service_team(user)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot verify serials")
    if _is_engineer(user) and not _engineer_can_work_on_service(db, service, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to you")
    if _is_vendor(user):
        vendor = _active_vendor_for_user(db, user)
        if vendor is None or service.assigned_vendor_id != vendor.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to your vendor")

    old_status = service.status
    verified = bulk_verify_units(
        db,
        service,
        user,
        _derive_service_context,
        _find_order_item_by_serial,
        unit_ids=body.unit_ids,
    )
    _log_status(
        db,
        service,
        action="Serials Verified (Bulk)",
        user=user,
        old_status=old_status,
        new_status=service.status,
        metadata={"unit_ids": [unit.id for unit in verified]},
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


def _raise_part_requests_from_observation(
    pdb: Session, service: ServiceRequest, serial_no: str | None, parts: list[str], user: User,
) -> None:
    """Parts an engineer lists in Observation go straight into the real approval queue (same svm->admin chain
    as the standalone "raise a part request" flow) instead of sitting as inert text nobody reviews."""
    names = [p.strip() for p in (parts or []) if p and p.strip()]
    if not names:
        return
    already = {
        (r.part_name_cache or "").strip().lower()
        for r in pdb.scalars(
            select(ItemRequestModel).where(
                ItemRequestModel.crm_service_request_id == service.id,
                ItemRequestModel.crm_serial_no == serial_no,
            )
        )
    }
    catalogue_by_name = {
        (p.part_name or "").strip().lower(): p.id
        for p in pdb.scalars(select(SparePart).where(SparePart.part_name.in_(names)))
    }
    for name in names:
        if name.lower() in already:
            continue
        parts_service.create_request(
            pdb,
            kind="part",
            description=f"Part needed for {service.request_no}, serial {serial_no or '—'}: {name}",
            user=user,
            crm_service_request_id=service.id,
            crm_service_request_no=service.request_no,
            crm_serial_no=serial_no,
            spare_part_id=catalogue_by_name.get(name.lower()),
            part_name_cache=name,
            # The engineer's observation already documents the problem — don't also demand the 4 proof
            # photos meant for someone manually raising a part request with nothing else on file.
            required_photos_override=0,
        )
        already.add(name.lower())
    pdb.commit()


def _sync_linked_part_requests(
    pdb: Session, service: ServiceRequest, serial_no: str | None, user: User, decision: str, remarks: str | None,
) -> None:
    """A part request raised straight from this unit's observation is the same decision as the
    recommendation itself — approving or rejecting the work should carry the part along with it,
    instead of making the Service Manager decide the same thing twice in two different screens.
    Only touches requests still awaiting a decision; anything already decided, or needing photos it
    doesn't have, is left for its own screen rather than failing the whole approval."""
    if not serial_no:
        return
    linked = pdb.scalars(
        select(ItemRequestModel).where(
            ItemRequestModel.crm_service_request_id == service.id,
            ItemRequestModel.crm_serial_no == serial_no,
            ItemRequestModel.stage.in_(("svm", "sub")),
        )
    ).all()
    if not linked:
        return
    for req in linked:
        try:
            if decision == "Approve":
                parts_service.approve(pdb, req, user=user)
            else:
                parts_service.reject(pdb, req, user=user, reason=remarks or "Rejected alongside the service recommendation")
        except (parts_service.WrongStage, parts_service.NotReady):
            continue
    pdb.commit()


@router.post("/{service_id}/observations", response_model=ServiceOut)
def submit_observation(service_id: int, body: ServiceObservationIn, db: Session = Depends(get_db), pdb: Session = Depends(get_parts_db), user: User = Depends(get_current_user)):
    service = _load_visible_service(db, service_id, user)
    can_review_recommendation = can_user_forward_at_all(user) or can_user_approve_at_all(user)
    if not (_is_engineer(user) or _is_vendor(user) or can_review_recommendation):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only engineer, vendor, or the reviewing team can submit observation")
    if _is_engineer(user) and not _engineer_can_work_on_service(db, service, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to you")
    if _is_vendor(user):
        vendor = _active_vendor_for_user(db, user)
        if vendor is None or service.assigned_vendor_id != vendor.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to your vendor")

    old_status = service.status
    engineer_id = user.id if _is_engineer(user) else None
    work_units = list_work_units(db, service.id, engineer_id=engineer_id)

    if body.unit_id is not None:
        unit = db.get(ServiceRequestUnit, body.unit_id)
        if unit is None or unit.service_request_id != service.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unit not found on this service request")
        submit_unit_observation(db, service, unit, user, body, _json_dump)
        _raise_part_requests_from_observation(pdb, service, unit.serial_no, body.parts_required, user)
    elif work_units:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Select a unit (serial row) for this observation")
    else:
        if service.status == "Pending Service Approval":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Observation is already submitted. Cancel it before submitting again.")
        observation = ServiceObservation(
            service_request_id=service.id,
            submitted_by_user_id=user.id,
            serial_no=service.serial_no,
            warranty_status=service.warranty_status,
            service_type=service.service_type,
            problem_found=body.problem_found,
            observation=body.observation,
            recommended_action=body.recommended_action,
            parts_required_json=_json_dump(body.parts_required),
            misc_required_json=_json_dump(body.misc_required),
            estimated_service_charge=body.estimated_service_charge,
            estimated_parts_charge=body.estimated_parts_charge,
            remarks=body.remarks,
            submitted_at=_now(),
        )
        db.add(observation)
        service.status = "Pending Service Approval"
        service.status_date = _now()
        _raise_part_requests_from_observation(pdb, service, service.serial_no, body.parts_required, user)

    _log_status(db, service, action="Observation Submitted", user=user, old_status=old_status, new_status=service.status, remarks=body.remarks)
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/observations/bulk", response_model=ServiceOut)
def submit_observations_bulk(
    service_id: int,
    body: ServiceBulkObservationsIn,
    db: Session = Depends(get_db),
    pdb: Session = Depends(get_parts_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not (_is_engineer(user) or _is_vendor(user)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only engineer or vendor can submit observations")
    if _is_engineer(user) and not _engineer_can_work_on_service(db, service, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to you")
    if _is_vendor(user):
        vendor = _active_vendor_for_user(db, user)
        if vendor is None or service.assigned_vendor_id != vendor.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to your vendor")

    old_status = service.status
    for item in body.observations:
        if item.unit_id is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "unit_id is required for each observation row")
    created = bulk_submit_observations(db, service, user, body.observations, _json_dump)
    for item, observation in zip(body.observations, created):
        _raise_part_requests_from_observation(pdb, service, observation.serial_no, item.parts_required, user)
    _log_status(
        db,
        service,
        action="Observations Submitted (Bulk)",
        user=user,
        old_status=old_status,
        new_status=service.status,
        metadata={"unit_ids": [row.service_request_unit_id for row in created]},
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/observations/cancel", response_model=ServiceOut)
def cancel_observation(
    service_id: int,
    body: ServiceObservationCancelIn = Body(default_factory=ServiceObservationCancelIn),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not (_is_engineer(user) or _is_vendor(user) or _is_service_team(user)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot cancel observations")
    if _is_engineer(user) and not _engineer_can_work_on_service(db, service, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to you")
    if _is_vendor(user):
        vendor = _active_vendor_for_user(db, user)
        if vendor is None or service.assigned_vendor_id != vendor.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to your vendor")

    engineer_id = user.id if _is_engineer(user) else None
    unit_id = body.unit_id
    old_status = service.status

    if unit_id is not None:
        observation = db.scalar(
            select(ServiceObservation).where(
                ServiceObservation.service_request_id == service.id,
                ServiceObservation.service_request_unit_id == unit_id,
            )
        )
        if observation is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "No observation found for this unit")
        linked_approval = db.scalar(select(ServiceApproval).where(ServiceApproval.observation_id == observation.id))
        if linked_approval is not None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Observation already has an approval decision")
        db.delete(observation)
        sync_service_request_from_units(db, service, engineer_id=engineer_id if engineer_id else None)
    else:
        if service.status != "Pending Service Approval":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Only pending observations can be cancelled")

        latest_observation = db.scalar(
            select(ServiceObservation)
            .where(ServiceObservation.service_request_id == service.id)
            .order_by(desc(ServiceObservation.submitted_at))
        )
        if latest_observation is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "No observation found to cancel")

        linked_approval = db.scalar(select(ServiceApproval).where(ServiceApproval.observation_id == latest_observation.id))
        if linked_approval is not None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Observation already has an approval decision")

        db.delete(latest_observation)
        work_units = list_work_units(db, service.id, engineer_id=engineer_id)
        if work_units:
            sync_service_request_from_units(db, service, engineer_id=engineer_id if engineer_id else None)
        else:
            service.status = "Serial Verified"
            service.status_date = _now()

    _log_status(
        db,
        service,
        action="Observation Cancelled",
        user=user,
        old_status=old_status,
        new_status=service.status,
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/forward", response_model=ServiceOut)
def service_forward_to_manager(
    service_id: int,
    body: ServiceForwardIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not can_user_forward_at_all(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the Service Team or Admin can review this before it reaches the Service Manager")
    if body.decision == "Reject" and not body.remarks:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Remarks are mandatory when sending back to the engineer")
    if body.unit_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "unit_id is required")

    unit = db.get(ServiceRequestUnit, body.unit_id)
    if unit is None or unit.service_request_id != service.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unit not found")
    old_status = service.status
    forward_unit_to_manager(db, service, unit, user, body.decision, body.remarks)
    sync_aggregate_service_status(db, service)
    _log_status(
        db, service,
        action="Forwarded to Service Manager" if body.decision == "Forward" else "Sent Back to Engineer",
        user=user, old_status=old_status, new_status=service.status, remarks=body.remarks,
        metadata={"unit_id": unit.id},
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/forward/bulk", response_model=ServiceOut)
def service_forward_to_manager_bulk(
    service_id: int,
    body: ServiceBulkForwardIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not can_user_forward_at_all(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the Service Team or Admin can review this before it reaches the Service Manager")
    if body.decision == "Reject" and not body.remarks:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Remarks are mandatory when sending back to the engineer")

    old_status = service.status
    forwarded = bulk_forward_units(db, service, user, body.decision, body.remarks, body.unit_ids)
    _log_status(
        db, service,
        action="Forwarded to Service Manager (Bulk)" if body.decision == "Forward" else "Sent Back to Engineer (Bulk)",
        user=user, old_status=old_status, new_status=service.status, remarks=body.remarks,
        metadata={"unit_ids": [u.id for u in forwarded]},
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


def _has_claim_for_unit(db: Session, service_id: int, serial_no: str | None) -> bool:
    """A unit can only be Recommended or Approved once at least one claim has been raised against it —
    raising it is how whoever's deciding records whether anything was found missing."""
    return bool(db.scalar(
        select(ShortageClaim.id)
        .where(ShortageClaim.service_request_id == service_id, ShortageClaim.serial_no == serial_no)
        .limit(1)
    ))


@router.post("/{service_id}/approval", response_model=ServiceOut)
def service_approval(
    service_id: int,
    body: ServiceApprovalIn,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    pdb: Session = Depends(get_parts_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not can_user_approve_at_all(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the Service Manager or Admin can decide this — your role can recommend, not approve")
    if body.decision == "Reject" and not body.remarks:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Remarks are mandatory when rejecting")

    old_status = service.status
    work_units = list_work_units(db, service.id)

    if body.unit_id is not None:
        unit = db.get(ServiceRequestUnit, body.unit_id)
        if unit is None or unit.service_request_id != service.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unit not found")
        observations = observations_for_service(db, service.id)
        observation = observations.get(unit.id)
        if observation is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "No observation found for this unit")
        if body.decision == "Approve" and not _has_claim_for_unit(db, service.id, unit.serial_no):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Raise a claim for this unit before it can be approved")
        approve_unit(db, service, unit, user, body.decision, body.remarks, observation)
        _sync_linked_part_requests(pdb, service, unit.serial_no, user, body.decision, body.remarks)
    elif work_units:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Approve each serial row individually or use bulk approval for all pending units",
        )
    else:
        if service.status != "Pending Service Approval":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Approval is enabled only after observation is submitted")
        latest_observation = db.scalar(
            select(ServiceObservation)
            .where(ServiceObservation.service_request_id == service.id)
            .order_by(desc(ServiceObservation.submitted_at))
        )
        if body.decision == "Approve":
            amount = unit_requested_amount(latest_observation)
            if not can_user_approve_amount(user, amount):
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    f"This needs Admin approval — the engineer's recommended work (₹{amount:,.0f}) is over the "
                    f"₹{APPROVAL_CAP_AMOUNT:,.0f} Service Manager limit.",
                )
        approval = ServiceApproval(
            service_request_id=service.id,
            observation_id=latest_observation.id if latest_observation else None,
            decision=body.decision,
            remarks=body.remarks,
            approved_by=user.id,
            approved_at=_now(),
        )
        db.add(approval)
        service.status = "Approved for Service" if body.decision == "Approve" else "Rejected"
        service.status_date = _now()
        if body.decision == "Approve":
            service.approved_at = _now()
        else:
            _clear_service_field_assignment_for_rejection(db, service)

    _log_status(db, service, action="Service Approved" if body.decision == "Approve" else "Service Rejected", user=user, old_status=old_status, new_status=service.status, remarks=body.remarks)
    db.commit()
    db.refresh(service)
    # A unit_id means this went through the per-serial recommend/approve/reject loop — one unit's
    # recommendation was rejected, not the whole job, so the other units, engineer assignment, and
    # customer documents must not be wiped.
    after_service_approval(background_tasks, db, service, decision=body.decision, remarks=body.remarks, full_reset=body.unit_id is None)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/approval/recommend", response_model=ServiceOut)
def service_approval_recommend(
    service_id: int,
    body: ServiceRecommendIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Service Manager's only action on a unit over their ₹2500 cap — it stays Pending Service Approval
    (Admin/Sub Admin already see it there, same screen, same modal) but logs that the Service Manager
    has reviewed and endorses it, so Admin isn't deciding blind."""
    service = _load_visible_service(db, service_id, user)
    role = canonical_role_key(user.role)
    if role not in SERVICE_MANAGER_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the Service Manager needs to recommend — Admin or Sub Admin can approve this directly")
    unit = db.get(ServiceRequestUnit, body.unit_id)
    if unit is None or unit.service_request_id != service.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unit not found")
    if unit.unit_status != "Pending Service Approval":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This unit is not pending approval")
    if not _has_claim_for_unit(db, service.id, unit.serial_no):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Raise a claim for this unit before it can be recommended")
    _log_status(
        db, service, action="Recommended to Admin", user=user,
        old_status=service.status, new_status=service.status,
        remarks=body.remarks, metadata={"unit_id": unit.id},
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/approval/bulk", response_model=ServiceOut)
def service_approval_bulk(
    service_id: int,
    body: ServiceBulkApprovalIn,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    pdb: Session = Depends(get_parts_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not can_user_approve_at_all(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the Service Manager or Admin can decide this — your role can recommend, not approve")
    if body.decision == "Reject" and not body.remarks:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Remarks are mandatory when rejecting")

    old_status = service.status
    approved = bulk_approve_units(db, service, user, body.decision, body.remarks, body.unit_ids)
    approved_units = {u.id: u for u in list_work_units(db, service.id)}
    for row in approved:
        unit = approved_units.get(row.service_request_unit_id)
        if unit is not None:
            _sync_linked_part_requests(pdb, service, unit.serial_no, user, body.decision, body.remarks)
    _log_status(
        db,
        service,
        action="Service Approved (Bulk)" if body.decision == "Approve" else "Service Rejected (Bulk)",
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks=body.remarks,
        metadata={"unit_ids": [row.service_request_unit_id for row in approved]},
    )
    db.commit()
    db.refresh(service)
    # Bulk approval always acts on specific units, never "the whole job" — same reasoning as the
    # single-unit path above.
    after_service_approval(background_tasks, db, service, decision=body.decision, remarks=body.remarks, full_reset=False)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/approval/cancel", response_model=ServiceOut)
def cancel_service_approval(service_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    service = _load_visible_service(db, service_id, user)
    if not _is_service_team(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Indcool Service can cancel approval")
    if service.status not in {"Approved for Service", "Rejected"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Only the current approval decision can be cancelled")

    latest_approval = db.scalar(
        select(ServiceApproval)
        .where(ServiceApproval.service_request_id == service.id)
        .order_by(desc(ServiceApproval.approved_at))
    )
    if latest_approval is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No approval decision found to cancel")

    db.delete(latest_approval)
    old_status = service.status
    service.status = "Pending Service Approval"
    service.status_date = _now()
    service.approved_at = None
    _log_status(db, service, action="Approval Cancelled", user=user, old_status=old_status, new_status=service.status)
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/completion", response_model=ServiceOut)
async def complete_service(
    service_id: int,
    background_tasks: BackgroundTasks,
    unit_id: int | None = Form(None),
    work_performed: str | None = Form(None),
    parts_replaced: str | None = Form(None),
    service_notes: str | None = Form(None),
    service_date: date | None = Form(None),
    old_part_serial_no: str | None = Form(None),
    new_part_serial_no: str | None = Form(None),
    final_amount: float | None = Form(None),
    completion_remarks: str | None = Form(None),
    completion_code: str | None = Form(None),
    proof_document: UploadFile | None = File(None),
    completion_status: str = Form("Service Completed"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not (_is_engineer(user) or _is_vendor(user)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only engineer or vendor can complete service")
    if _is_engineer(user) and not _engineer_can_work_on_service(db, service, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to you")
    if _is_vendor(user):
        vendor = _active_vendor_for_user(db, user)
        if vendor is None or service.assigned_vendor_id != vendor.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to your vendor")
    allowed_completion_statuses = {"Service Completed", "Waiting for Part", "Customer Not Available"}
    if completion_status not in allowed_completion_statuses:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid completion status")
    is_completed = completion_status == "Service Completed"
    if is_completed and (proof_document is None or not proof_document.filename):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Completion proof document is required")
    try:
        verified_code = validate_engineer_completion_code(service, completion_code) if is_completed else None
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    proof_path = await save_upload(proof_document, module="services") if proof_document and proof_document.filename else None
    old_status = service.status

    completion_body = ServiceCompletionIn(
        unit_id=unit_id,
        work_performed=work_performed,
        parts_replaced=_json_load(parts_replaced, []),
        service_notes=service_notes,
        service_date=service_date or date.today(),
        old_part_serial_no=old_part_serial_no,
        new_part_serial_no=new_part_serial_no,
        final_amount=final_amount,
        completion_remarks=completion_remarks,
        engineer_completion_code=verified_code,
        completion_status=completion_status,
    )

    if unit_id is not None:
        unit = db.get(ServiceRequestUnit, unit_id)
        if unit is None or unit.service_request_id != service.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unit not found")
        completion = complete_unit(
            db,
            service,
            unit,
            user,
            _is_engineer(user),
            _is_vendor(user),
            service.assigned_vendor_id if _is_vendor(user) else None,
            completion_body,
            proof_path,
            _json_dump,
            _json_load,
        )
    elif list_work_units(db, service.id):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "unit_id is required when completing a specific serial")
    else:
        if service.status not in {"Approved for Service", "Service In Progress"}:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Service can be completed only after approval")
        completion = ServiceCompletion(
            service_request_id=service.id,
            performed_by_type="engineer" if _is_engineer(user) else "vendor",
            performed_by_user_id=user.id if _is_engineer(user) else None,
            performed_by_vendor_id=service.assigned_vendor_id if _is_vendor(user) else None,
            work_performed=work_performed,
            parts_replaced_json=_json_dump(_json_load(parts_replaced, [])),
            service_notes=service_notes,
            service_date=service_date or date.today(),
            old_part_serial_no=old_part_serial_no,
            new_part_serial_no=new_part_serial_no,
            customer_acknowledgement_path=proof_path,
            final_amount=final_amount,
            completion_remarks=completion_remarks,
            engineer_completion_code=verified_code,
            completed_at=_now(),
        )
        db.add(completion)
        service.status = "Completion Pending Approval" if completion_status == "Service Completed" else completion_status
        service.status_date = _now()
        if is_completed:
            service.completed_at = _now()
        if service.order_item_id:
            item = db.get(OrderItem, service.order_item_id)
            if item is not None and service.service_type == "Free Service":
                item.service_consume_count = (item.service_consume_count or 0) + 1

    _log_status(
        db,
        service,
        action=completion_status,
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks=completion_remarks,
        metadata={"proof_document": proof_path},
    )
    _write_service_summary_to_serial_history(db, service, completion, user)
    db.commit()
    db.refresh(service)
    after_service_status_change(background_tasks, db, service, old_status=old_status, remarks=completion_remarks)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/completion/cancel", response_model=ServiceOut)
def cancel_service_completion(service_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    service = _load_visible_service(db, service_id, user)
    if not (_is_engineer(user) or _is_vendor(user) or _is_service_team(user)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot cancel service completion")
    if _is_engineer(user) and not _engineer_can_work_on_service(db, service, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to you")
    if _is_vendor(user):
        vendor = _active_vendor_for_user(db, user)
        if vendor is None or service.assigned_vendor_id != vendor.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to your vendor")
    if service.status == "Service Completed":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Cancel payment request before cancelling completion")
    if service.status != "Completion Pending Approval":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Only a pending or submitted completion can be cancelled")

    latest_completion = db.scalar(
        select(ServiceCompletion)
        .where(ServiceCompletion.service_request_id == service.id)
        .order_by(desc(ServiceCompletion.completed_at))
    )
    if latest_completion is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No completion found to cancel")

    db.delete(latest_completion)
    old_status = service.status
    service.status = "Approved for Service"
    service.status_date = _now()
    service.completed_at = None
    if service.order_item_id:
        item = db.get(OrderItem, service.order_item_id)
        if item is not None and service.service_type == "Free Service" and (item.service_consume_count or 0) > 0:
            item.service_consume_count = (item.service_consume_count or 0) - 1
    _log_status(db, service, action="Completion Cancelled", user=user, old_status=old_status, new_status=service.status)
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/completion-approval", response_model=ServiceOut)
def review_completion(
    service_id: int,
    unit_id: int | None = Form(None),
    decision: str = Form(...),
    remarks: str | None = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not _is_workflow_admin(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin or Indcool Service can review completion")
    old_status = service.status
    unit = db.get(ServiceRequestUnit, unit_id) if unit_id is not None else None
    if unit_id is not None and (unit is None or unit.service_request_id != service.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unit not found")
    if unit is None and service.status != "Completion Pending Approval":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This completion is not awaiting approval")
    if unit is not None and unit.unit_status != "Completion Pending Approval":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This completion is not awaiting approval")
    if decision.strip().lower() == "approve":
        if unit is not None:
            unit.unit_status = "Service Completed"
        else:
            service.status = "Service Completed"
        action = "Completion Approved"
    elif decision.strip().lower() == "reject":
        if unit is not None:
            completion = db.scalar(
                select(ServiceCompletion).where(
                    ServiceCompletion.service_request_id == service.id,
                    ServiceCompletion.service_request_unit_id == unit.id,
                )
            )
            if completion is not None:
                db.delete(completion)
            unit.unit_status = "Approved for Service"
        else:
            service.status = "Approved for Service"
        action = "Completion Rejected"
    else:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Decision must be Approve or Reject")
    sync_aggregate_service_status(db, service)
    _log_status(db, service, action=action, user=user, old_status=old_status, new_status=service.status, remarks=remarks, metadata={"unit_id": unit_id})
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/payment-request", response_model=ServiceOut)
async def raise_payment_request(
    service_id: int,
    unit_id: int | None = Form(None),
    customer_charge_amount: float | None = Form(None),
    settlement_service_amount: float | None = Form(None),
    settlement_parts_amount: float | None = Form(None),
    total_requested_amount: float | None = Form(None),
    payment_type: str | None = Form(None),
    remarks: str | None = Form(None),
    qr_code: UploadFile | None = File(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not (_is_engineer(user) or _is_vendor(user) or _is_service_team(user)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot raise payment request")
    if _is_engineer(user) and not _engineer_can_work_on_service(db, service, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to you")
    if _is_vendor(user):
        vendor = _active_vendor_for_user(db, user)
        if vendor is None or service.assigned_vendor_id != vendor.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to your vendor")
    normalized_payment_type = (payment_type or "").strip()
    if normalized_payment_type not in {"Cash", "UPI"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment type must be Cash or UPI")
    if normalized_payment_type == "UPI" and (qr_code is None or not qr_code.filename):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "QR Code is required when payment type is UPI")
    qr_path = None
    if qr_code is not None and qr_code.filename:
        qr_path = await save_upload(qr_code, module="services", reencode_images=False)
    old_status = service.status
    requested_by_type = "service_team" if _is_service_team(user) else "engineer" if _is_engineer(user) else "vendor"
    has_unit_workflow = bool(list_work_units(db, service.id))

    if unit_id is not None:
        unit = db.get(ServiceRequestUnit, unit_id)
        if unit is None or unit.service_request_id != service.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unit not found")
        payment_request = raise_payment_for_unit(
            db,
            service,
            unit,
            user,
            requested_by_type,
            service.assigned_vendor_id if _is_vendor(user) else None,
            normalized_payment_type,
            qr_path,
            customer_charge_amount,
            settlement_service_amount,
            settlement_parts_amount,
            total_requested_amount,
            remarks,
        )
        unit_stages = installation_payment_approval_stages(total_requested_amount)
        stage = first_payment_stage(unit_stages)
        payload = approval_stage_payload(stage.key, unit_stages)
        payment_request.approval_status = "Pending"
        payment_request.approval_stage = payload["payment_approval_stage"]
        payment_request.approval_stage_label = payload["payment_approval_stage_label"]
        payment_request.approval_step = payload["payment_approval_step"]
        payment_request.approval_total_steps = payload["payment_approval_total_steps"]
        payment_request.next_approver_role = payload["payment_next_approver_role"]
        sync_aggregate_service_status(db, service)
    elif has_unit_workflow:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "unit_id is required when raising payment for a specific serial")
    else:
        if service.status != "Service Completed":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment request is enabled only after service completion")
        payment_request = ServicePaymentRequest(
            service_request_id=service.id,
            requested_by_type=requested_by_type,
            requested_by_user_id=user.id if requested_by_type != "vendor" else None,
            requested_by_vendor_id=service.assigned_vendor_id if requested_by_type == "vendor" else None,
            service_type=service.service_type,
            customer_charge_amount=customer_charge_amount,
            settlement_service_amount=settlement_service_amount,
            settlement_parts_amount=settlement_parts_amount,
            total_requested_amount=total_requested_amount,
            payment_type=normalized_payment_type,
            payment_qr_code_path=qr_path,
            remarks=remarks,
            status="Requested",
            created_at=_now(),
            updated_at=_now(),
        )
        whole_stages = installation_payment_approval_stages(total_requested_amount)
        stage = first_payment_stage(whole_stages)
        payload = approval_stage_payload(stage.key, whole_stages)
        payment_request.approval_status = "Pending"
        payment_request.approval_stage = payload["payment_approval_stage"]
        payment_request.approval_stage_label = payload["payment_approval_stage_label"]
        payment_request.approval_step = payload["payment_approval_step"]
        payment_request.approval_total_steps = payload["payment_approval_total_steps"]
        payment_request.next_approver_role = payload["payment_next_approver_role"]
        db.add(payment_request)
        service.status = "Payment Requested"
        service.status_date = _now()

    _log_status(
        db,
        service,
        action="Payment Requested",
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks=remarks,
        metadata={"payment_type": normalized_payment_type, "payment_qr_code_path": qr_path},
    )
    db.flush()
    notify_payment_stage(
        db,
        module="services",
        entity_id=service.id,
        entity_ref=str(payment_request.id),
        title=f"Service {service.request_no}",
        href=f"/services/{service.id}",
        entity_status=service.status,
        stage_key=payment_request.approval_stage,
        occurred_at=payment_request.created_at,
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/payment-request/cancel", response_model=ServiceOut)
def cancel_payment_request(
    service_id: int,
    unit_id: int | None = Form(None),
    remarks: str | None = Form(None),
    reject: bool = Form(False),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not reject and not (_is_engineer(user) or _is_vendor(user) or _is_service_team(user)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot cancel payment request")
    if reject and not (remarks or "").strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Remarks are required when rejecting a payment request")
    if _is_engineer(user) and not _engineer_can_work_on_service(db, service, user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to you")
    if _is_vendor(user):
        vendor = _active_vendor_for_user(db, user)
        if vendor is None or service.assigned_vendor_id != vendor.id:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This request is not assigned to your vendor")

    old_status = service.status
    action = "Payment Rejected" if reject else "Payment Request Cancelled"

    if unit_id is not None:
        unit = db.get(ServiceRequestUnit, unit_id)
        if unit is None or unit.service_request_id != service.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unit not found")
        if reject:
            payment = db.scalar(
                select(ServicePaymentRequest)
                .where(
                    ServicePaymentRequest.service_request_id == service.id,
                    ServicePaymentRequest.service_request_unit_id == unit.id,
                )
                .order_by(desc(ServicePaymentRequest.created_at))
            )
            if payment is None:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "No payment request found for this serial")
            unit_stages = installation_payment_approval_stages(
                float(payment.total_requested_amount) if payment.total_requested_amount is not None else None
            )
            ensure_current_stage_approver(user, payment.approval_stage, unit_stages)
            record_payment_approval(
                db,
                module="services",
                entity_id=service.id,
                service_payment_request_id=payment.id,
                stage_key=payment.approval_stage,
                decision="Rejected",
                user=user,
                remarks=remarks,
                stages=unit_stages,
            )
            resolve_payment_stage_actions(
                db,
                module="services",
                entity_id=service.id,
                entity_ref=str(payment.id),
            )
            back_to = previous_stage(payment.approval_stage, unit_stages)
            if back_to is not None:
                payload = approval_stage_payload(back_to.key, unit_stages)
                payment.approval_status = "Pending"
                payment.approval_stage = payload["payment_approval_stage"]
                payment.approval_stage_label = payload["payment_approval_stage_label"]
                payment.approval_step = payload["payment_approval_step"]
                payment.approval_total_steps = payload["payment_approval_total_steps"]
                payment.next_approver_role = payload["payment_next_approver_role"]
                payment.updated_at = _now()
                payment.remarks = remarks
                action = f"Payment Returned to {back_to.label}"
            else:
                payment.status = "Rejected"
                payment.approval_status = "Rejected"
                payment.processed_at = _now()
                payment.processed_by_user_id = user.id
                payment.updated_at = _now()
                payment.remarks = remarks
                unit.unit_status = "Service Completed"
                sync_aggregate_service_status(db, service)
        else:
            cancel_payment_for_unit(db, service, unit)
    else:
        if service.status != "Payment Requested":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Only active payment requests can be cancelled")
        latest_payment = db.scalar(
            select(ServicePaymentRequest)
            .where(ServicePaymentRequest.service_request_id == service.id)
            .order_by(desc(ServicePaymentRequest.created_at))
        )
        if latest_payment is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "No payment request found to cancel")
        if reject:
            whole_stages = installation_payment_approval_stages(
                float(latest_payment.total_requested_amount) if latest_payment.total_requested_amount is not None else None
            )
            ensure_current_stage_approver(user, latest_payment.approval_stage, whole_stages)
            record_payment_approval(
                db,
                module="services",
                entity_id=service.id,
                service_payment_request_id=latest_payment.id,
                stage_key=latest_payment.approval_stage,
                decision="Rejected",
                user=user,
                remarks=remarks,
                stages=whole_stages,
            )
            resolve_payment_stage_actions(
                db,
                module="services",
                entity_id=service.id,
                entity_ref=str(latest_payment.id),
            )
            back_to = previous_stage(latest_payment.approval_stage, whole_stages)
            if back_to is not None:
                payload = approval_stage_payload(back_to.key, whole_stages)
                latest_payment.approval_status = "Pending"
                latest_payment.approval_stage = payload["payment_approval_stage"]
                latest_payment.approval_stage_label = payload["payment_approval_stage_label"]
                latest_payment.approval_step = payload["payment_approval_step"]
                latest_payment.approval_total_steps = payload["payment_approval_total_steps"]
                latest_payment.next_approver_role = payload["payment_next_approver_role"]
                latest_payment.updated_at = _now()
                latest_payment.remarks = remarks
                action = f"Payment Returned to {back_to.label}"
            else:
                latest_payment.status = "Rejected"
                latest_payment.approval_status = "Rejected"
                latest_payment.processed_at = _now()
                latest_payment.processed_by_user_id = user.id
                latest_payment.updated_at = _now()
                latest_payment.remarks = remarks
                service.status = "Service Completed"
                service.status_date = _now()
        else:
            db.delete(latest_payment)
            service.status = "Service Completed"
            service.status_date = _now()

    _log_status(
        db,
        service,
        action=action,
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks=remarks,
        metadata={"unit_id": unit_id} if unit_id is not None else None,
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/payment-approval", response_model=ServiceOut)
async def approve_service_payment(
    service_id: int,
    background_tasks: BackgroundTasks,
    approved_amount: float = Form(...),
    payment_type: str | None = Form(None),
    remarks: str | None = Form(None),
    unit_id: int | None = Form(None),
    decision: str = Form("Approved"),
    proof_document: UploadFile | None = File(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    body = ServicePaymentCompleteIn(
        approved_amount=approved_amount,
        payment_type=payment_type,
        remarks=remarks,
        unit_id=unit_id,
        decision=decision,
    )
    service = _load_visible_service(db, service_id, user)
    if body.unit_id is None and service.status != "Payment Requested":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment can be approved only after a payment request is raised")
    if body.decision == "Approved" and body.approved_amount < 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Approved amount cannot be negative")

    if body.unit_id is not None:
        unit = db.get(ServiceRequestUnit, body.unit_id)
        if unit is None or unit.service_request_id != service.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Unit not found")
        latest_payment = db.scalar(
            select(ServicePaymentRequest)
            .where(
                ServicePaymentRequest.service_request_id == service.id,
                ServicePaymentRequest.service_request_unit_id == unit.id,
            )
            .order_by(desc(ServicePaymentRequest.created_at))
        )
    else:
        if list_work_units(db, service.id) and service.status == "Service In Progress":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "unit_id is required to approve payment for a specific serial")
        if service.status != "Payment Requested":
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment can be approved only after a payment request is raised")
        latest_payment = db.scalar(
            select(ServicePaymentRequest)
            .where(ServicePaymentRequest.service_request_id == service.id)
            .order_by(desc(ServicePaymentRequest.created_at))
        )

    if latest_payment is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No payment request found to approve")
    if latest_payment.approval_status in {"Approved", "Rejected"} or latest_payment.status == "Processed":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This payment request is already finalized")
    if (
        body.decision == "Approved"
        and latest_payment.total_requested_amount is not None
        and body.approved_amount > float(latest_payment.total_requested_amount)
    ):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Approved amount cannot exceed the amount that was actually requested",
        )
    payment_stages = installation_payment_approval_stages(
        float(latest_payment.total_requested_amount) if latest_payment.total_requested_amount is not None else None
    )
    ensure_current_stage_approver(user, latest_payment.approval_stage, payment_stages)
    admin_bypass = is_system_admin(user)
    effective_stage_key = "admin" if admin_bypass else latest_payment.approval_stage
    if proof_document is not None and proof_document.filename and not is_system_admin(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin can upload payment proof")
    resolve_payment_stage_actions(
        db,
        module="services",
        entity_id=service.id,
        entity_ref=str(latest_payment.id),
    )

    old_status = service.status
    if body.decision == "Rejected":
        if not (body.remarks or "").strip():
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Remarks are required when rejecting a payment request")
        record_payment_approval(
            db,
            module="services",
            entity_id=service.id,
            service_payment_request_id=latest_payment.id,
            stage_key=effective_stage_key,
            decision="Rejected",
            user=user,
            remarks=body.remarks,
            stages=payment_stages,
        )
        back_to = None if admin_bypass else previous_stage(latest_payment.approval_stage, payment_stages)
        if back_to is not None:
            # A return always goes back exactly one step to whoever approved it last, never all
            # the way to the engineer from partway through the chain -- only Service Role
            # returning it has nowhere earlier to go but Service Completed (raise payment again).
            payload = approval_stage_payload(back_to.key, payment_stages)
            latest_payment.approval_status = "Pending"
            latest_payment.approval_stage = payload["payment_approval_stage"]
            latest_payment.approval_stage_label = payload["payment_approval_stage_label"]
            latest_payment.approval_step = payload["payment_approval_step"]
            latest_payment.approval_total_steps = payload["payment_approval_total_steps"]
            latest_payment.next_approver_role = payload["payment_next_approver_role"]
            latest_payment.updated_at = _now()
            latest_payment.remarks = body.remarks
            _log_status(
                db,
                service,
                action=f"Payment Returned to {back_to.label}",
                user=user,
                old_status=old_status,
                new_status=service.status,
                remarks=body.remarks,
                metadata={"payment_request_id": latest_payment.id, "returned_to": back_to.key},
            )
            notify_payment_stage(
                db,
                module="services",
                entity_id=service.id,
                entity_ref=str(latest_payment.id),
                title=f"Service {service.request_no}",
                href=f"/services/{service.id}",
                entity_status=service.status,
                stage_key=latest_payment.approval_stage,
                occurred_at=_now(),
                stages=payment_stages,
            )
            db.commit()
            db.refresh(service)
            return _hydrate_service(db, service, user=user)

        latest_payment.status = "Rejected"
        latest_payment.approval_status = "Rejected"
        latest_payment.processed_at = _now()
        latest_payment.processed_by_user_id = user.id
        latest_payment.updated_at = _now()
        latest_payment.remarks = body.remarks
        if latest_payment.service_request_unit_id:
            unit = db.get(ServiceRequestUnit, latest_payment.service_request_unit_id)
            if unit is not None:
                unit.unit_status = "Service Completed"
            sync_aggregate_service_status(db, service)
        else:
            service.status = "Service Completed"
            service.status_date = _now()
        _log_status(
            db,
            service,
            action="Payment Rejected",
            user=user,
            old_status=old_status,
            new_status=service.status,
            remarks=body.remarks,
            metadata={"payment_request_id": latest_payment.id, "approval_stage": latest_payment.approval_stage},
        )
        db.commit()
        db.refresh(service)
        after_service_status_change(background_tasks, db, service, old_status=old_status, remarks=body.remarks)
        return _hydrate_service(db, service, user=user)

    record_payment_approval(
        db,
        module="services",
        entity_id=service.id,
        service_payment_request_id=latest_payment.id,
        stage_key=effective_stage_key,
        decision="Approved",
        user=user,
        remarks=body.remarks,
        stages=payment_stages,
    )

    if not admin_bypass and not is_final_stage(latest_payment.approval_stage, payment_stages):
        following_stage = next_stage(latest_payment.approval_stage, payment_stages)
        payload = approval_stage_payload(following_stage.key if following_stage else None, payment_stages)
        latest_payment.approval_status = "Pending"
        latest_payment.approval_stage = payload["payment_approval_stage"]
        latest_payment.approval_stage_label = payload["payment_approval_stage_label"]
        latest_payment.approval_step = payload["payment_approval_step"]
        latest_payment.approval_total_steps = payload["payment_approval_total_steps"]
        latest_payment.next_approver_role = payload["payment_next_approver_role"]
        latest_payment.approved_amount = body.approved_amount
        latest_payment.updated_at = _now()
        if body.remarks:
            latest_payment.remarks = body.remarks
        _log_status(
            db,
            service,
            action="Payment Stage Approved",
            user=user,
            old_status=old_status,
            new_status=service.status,
            remarks=body.remarks,
            metadata={"payment_request_id": latest_payment.id, "next_stage": latest_payment.approval_stage},
        )
        notify_payment_stage(
            db,
            module="services",
            entity_id=service.id,
            entity_ref=str(latest_payment.id),
            title=f"Service {service.request_no}",
            href=f"/services/{service.id}",
            entity_status=service.status,
            stage_key=latest_payment.approval_stage,
            occurred_at=_now(),
            stages=payment_stages,
        )
        db.commit()
        db.refresh(service)
        return _hydrate_service(db, service, user=user)

    payment_type = body.payment_type or latest_payment.payment_type or "Cash"
    if payment_type == "UPI" and not latest_payment.payment_qr_code_path:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "QR Code is required before approving UPI payment")
    if is_system_admin(user) and payment_type == "UPI" and (proof_document is None or not proof_document.filename) and not latest_payment.payment_proof_file_path:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Upload Payment Proof / Document is required when payment type is UPI")
    proof_path = await save_upload(proof_document, module="services") if proof_document and proof_document.filename else None

    transaction = PaymentTransaction(
        payment_type=payment_type,
        total_amount=body.approved_amount,
        request_count=1,
        recorded_by_user_id=user.id,
        # The payment request's own requester, not the request's current assigned_engineer_id --
        # that field is mutable and can be overwritten by a later unit (re)assignment on the same
        # multi-unit request before this payment is approved (security review).
        engineer_user_id=latest_payment.requested_by_user_id or service.assigned_engineer_id,
    )
    db.add(transaction)
    db.flush()
    post_job_payout(
        db,
        engineer_user_id=transaction.engineer_user_id,
        amount=float(transaction.total_amount),
        description=f"Service {service.request_no} — job payout",
        source_id=transaction.id,
    )

    latest_payment.status = "Processed"
    latest_payment.approval_status = "Approved"
    latest_payment.approval_stage = "admin"
    latest_payment.approval_stage_label = "Completed"
    latest_payment.next_approver_role = None
    latest_payment.approved_amount = body.approved_amount
    if proof_path:
        latest_payment.payment_proof_file_path = proof_path
    latest_payment.processed_at = _now()
    latest_payment.processed_by_user_id = user.id
    latest_payment.payment_transaction_id = transaction.id
    latest_payment.updated_at = _now()
    if body.remarks:
        latest_payment.remarks = body.remarks

    is_vendor_payee = latest_payment.requested_by_type == "vendor"
    if is_vendor_payee:
        payee_vendor = db.get(Vendor, latest_payment.requested_by_vendor_id) if latest_payment.requested_by_vendor_id else None
        payee_email, payee_name = (payee_vendor.email, payee_vendor.name_of_firm) if payee_vendor else (None, None)
    else:
        payee_user = db.get(User, latest_payment.requested_by_user_id) if latest_payment.requested_by_user_id else None
        payee_email, payee_name = (payee_user.email, payee_user.name) if payee_user else (None, None)
    notify_payment_credited(
        background_tasks,
        payee_email=payee_email,
        payee_name=payee_name,
        module="service",
        label=service.request_no or f"#{service.id}",
        amount=float(body.approved_amount or 0),
        payment_type=payment_type,
        payment_reference=latest_payment.payment_reference,
        payment_paid_on=latest_payment.payment_paid_on,
    )

    if latest_payment.service_request_unit_id:
        unit = db.get(ServiceRequestUnit, latest_payment.service_request_unit_id)
        if unit is not None:
            unit.unit_status = "Payment Completed"
        sync_aggregate_service_status(db, service)
    else:
        service.status = "Payment Completed"
        service.status_date = _now()

    _log_status(
        db,
        service,
        action="Payment Approved",
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks=body.remarks,
        metadata={"payment_request_id": latest_payment.id, "approved_amount": body.approved_amount, "payment_transaction_id": transaction.id, "approval_stage": latest_payment.approval_stage},
    )
    completion_for_history = None
    if latest_payment.service_request_unit_id:
        completion_for_history = db.scalar(
            select(ServiceCompletion).where(
                ServiceCompletion.service_request_id == service.id,
                ServiceCompletion.service_request_unit_id == latest_payment.service_request_unit_id,
            )
        )
    else:
        completion_for_history = db.scalar(
            select(ServiceCompletion)
            .where(ServiceCompletion.service_request_id == service.id)
            .order_by(desc(ServiceCompletion.completed_at))
        )
    if completion_for_history is not None:
        write_service_completion_serial_history(
            db,
            service,
            completion_for_history,
            performed_by_user_id=completion_for_history.performed_by_user_id,
        )
    _resolve_linked_complaint_from_service(db, service, user, body.remarks)
    db.commit()
    db.refresh(service)
    after_service_status_change(background_tasks, db, service, old_status=old_status, remarks=body.remarks)
    return _hydrate_service(db, service, user=user)


@router.patch("/{service_id}/payment-amount", response_model=ServiceOut)
def admin_update_service_payment_amount(
    service_id: int,
    body: AdminServicePaymentUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not is_operations_admin(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admin can update payment amounts")
    service = _load_visible_service(db, service_id, user)
    data = body.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No payment fields provided")

    latest_payment = db.scalar(
        select(ServicePaymentRequest)
        .where(ServicePaymentRequest.service_request_id == service.id)
        .order_by(desc(ServicePaymentRequest.created_at))
    )
    if latest_payment is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No payment request found to update")

    for amount_field in (
        "approved_amount",
        "total_requested_amount",
        "customer_charge_amount",
        "settlement_service_amount",
        "settlement_parts_amount",
    ):
        if amount_field in data and data[amount_field] is not None and data[amount_field] < 0:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment amount cannot be negative")

    if "payment_type" in data and data["payment_type"] is not None:
        normalized = (data["payment_type"] or "").strip()
        if normalized not in {"Cash", "UPI"}:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment type must be Cash or UPI")
        data["payment_type"] = normalized

    for field, value in data.items():
        setattr(latest_payment, field, value)
    latest_payment.updated_at = _now()
    if "approved_amount" in data and data["approved_amount"] is not None:
        latest_payment.processed_at = _now()
        latest_payment.processed_by_user_id = user.id
        if latest_payment.payment_transaction_id:
            transaction = db.get(PaymentTransaction, latest_payment.payment_transaction_id)
            if transaction is not None:
                transaction.total_amount = data["approved_amount"]
                if data.get("payment_type"):
                    transaction.payment_type = data["payment_type"]
                transaction.recorded_by_user_id = user.id
                transaction.recorded_at = _now()
    elif latest_payment.payment_transaction_id and data.get("payment_type"):
        transaction = db.get(PaymentTransaction, latest_payment.payment_transaction_id)
        if transaction is not None:
            transaction.payment_type = data["payment_type"]
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/close", response_model=ServiceOut)
def close_service_request(
    service_id: int,
    background_tasks: BackgroundTasks,
    remarks: str | None = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not _is_service_team(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Indcool Service can close service requests")
    if service.status == "Closed":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This service request is already closed")

    old_status = service.status
    close_service_with_units(db, service)
    sync_aggregate_service_status(db, service)
    if service.status != "Closed":
        _enforce_transition(service.status, "Closed")
        service.status = "Closed"
    service.status_date = _now()
    service.closed_at = _now()
    _log_status(
        db,
        service,
        action="Service Request Closed",
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks=remarks,
    )
    _resolve_linked_complaint_from_service(db, service, user, remarks)
    db.commit()
    db.refresh(service)
    after_service_status_change(background_tasks, db, service, old_status=old_status, remarks=remarks)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/reopen-to-engineer", response_model=ServiceOut)
def reopen_service_for_engineer(
    service_id: int,
    background_tasks: BackgroundTasks,
    remarks: str | None = Form(None),
    unit_id: int | None = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not _is_service_team(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Indcool Service can reopen service requests")
    if not remarks or not remarks.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Remarks are required when reopening to engineer")

    old_status = service.status
    reopen_service_to_engineer(db, service, unit_id=unit_id)
    service.status_date = _now()
    _log_status(
        db,
        service,
        action="Reopened to Engineer",
        user=user,
        old_status=old_status,
        new_status=service.status,
        remarks=remarks.strip(),
        metadata={"unit_id": unit_id} if unit_id else None,
    )
    db.commit()
    db.refresh(service)
    after_service_status_change(background_tasks, db, service, old_status=old_status, remarks=remarks)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/status", response_model=ServiceOut)
def update_service_status(
    service_id: int,
    background_tasks: BackgroundTasks,
    new_status: str = Form(...),
    remarks: str | None = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not can_manage_service_workflow(db, user, "can_edit"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Service workflow edit permission is required for Admin or Service Manager")
    if new_status not in SERVICE_STATUSES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid status")
    old_status = service.status
    entering_team_review = (
        new_status == "Service Team Review"
        and (
            new_status == old_status
            or old_status == "Admin Review Document"
            or service_workflow_is_revert(old_status, new_status)
        )
    )
    if entering_team_review:
        on_enter_service_team_review(db, service)
    elif (
        service_workflow_is_revert(old_status, new_status) or new_status == old_status
    ):
        reset_service_workflow_from_status(db, service, new_status)
    align_units_to_service_status(db, service, new_status)
    service.status = new_status
    service.status_date = _now()
    if new_status == "Closed":
        service.closed_at = _now()
    _log_status(db, service, action="Status Changed", user=user, old_status=old_status, new_status=new_status, remarks=remarks)
    _resolve_linked_complaint_from_service(db, service, user, remarks)
    db.commit()
    db.refresh(service)
    after_service_status_change(background_tasks, db, service, old_status=old_status, remarks=remarks)
    return _hydrate_service(db, service, user=user)


def _can_reject(user: User) -> bool:
    return canonical_role_key(user.role) in {"admin", "service_manager"}


@router.get("/lookup/reject-reasons")
def reject_reasons(user: User = Depends(get_current_user)):
    return {"allowed": _can_reject(user), "reasons": [{"code": k, "label": v[0], "customer_text": v[1]} for k, v in service_closure.REJECT_REASONS.items()]}


@router.post("/{service_id}/reject", response_model=ServiceOut)
def reject_service_request(service_id: int, body: ServiceRejectIn, background_tasks: BackgroundTasks, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    service = _load_visible_service(db, service_id, user)
    if not _can_reject(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin or Service Manager can reject a service request")
    if service.rejected_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This service request is already rejected")
    if service.status in service_closure.NOT_REJECTABLE:
        raise HTTPException(status.HTTP_409_CONFLICT, f"A request in '{service.status}' cannot be rejected")
    reason = service_closure.REJECT_REASONS.get(body.reason)
    if reason is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Choose a reason")
    remarks = body.remarks.strip()
    if len(remarks) < 10:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Write remarks of at least 10 characters")
    label, customer_text = reason
    if body.reason == "other":
        customer_text = (body.customer_text or "").strip()
        if len(customer_text) < 10:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Write the sentence the customer will read")
    old_status = service_closure.mark_rejected(db, service)
    _log_status(db, service, action="Rejected", user=user, old_status=old_status, new_status=service.status,
                remarks=f"{label}: {remarks}", metadata={"reason": body.reason, "customer_text": customer_text})
    email = (service.customer_email or "").strip()
    complaint = db.get(Complaint, service.complaint_id) if service.complaint_id else None
    if email:
        raised = service.request_date.strftime("%d/%m/%Y") if service.request_date else "-"
        background_tasks.add_task(service_closure.send_rejection_mail, email, service.customer_name, service.request_no,
                                  complaint.comp_no if complaint else None, raised, customer_text)
    _log_status(db, service, action="Rejection mail queued for customer" if email else "No customer email: rejection mail not sent",
                user=user, old_status=service.status, new_status=service.status, remarks=email or None)
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.get("/{service_id}/audit")
def service_audit(service_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Everything that ever happened to this request and its complaint, newest first."""
    service = _load_visible_service(db, service_id, user)
    complaint = db.get(Complaint, service.complaint_id) if service.complaint_id else None
    entries = [{"source": "Service request", "ref": service.request_no, "action": row.action, "old_status": row.old_status,
                "new_status": row.new_status, "by": _user_name(db, row.performed_by) or row.performed_role or "System",
                "role": row.performed_role, "remarks": row.remarks, "at": row.created_at}
               for row in db.scalars(select(ServiceStatusLog).where(ServiceStatusLog.service_request_id == service.id))]
    if complaint is not None:
        entries += [{"source": "Complaint", "ref": complaint.comp_no, "action": row.action_taken or "Updated", "old_status": row.old_status,
                     "new_status": row.new_status, "by": _user_name(db, row.changed_by) or "System", "role": None,
                     "remarks": row.remark, "at": row.changed_at}
                    for row in db.scalars(select(ComplaintStatusLog).where(ComplaintStatusLog.complaint_id == complaint.id))]
    entries.sort(key=lambda e: e["at"].replace(tzinfo=None) if e["at"] else datetime.min, reverse=True)
    earlier = []
    mobile = (service.customer_mobile or "").strip()
    if mobile:
        earlier = [{"id": row.id, "request_no": row.request_no, "rejected_at": row.rejected_at}
                   for row in db.scalars(select(ServiceRequest).where(
                       ServiceRequest.customer_mobile == mobile, ServiceRequest.rejected_at.is_not(None),
                       ServiceRequest.id < service.id, ServiceRequest.deleted_at.is_(None)).order_by(desc(ServiceRequest.id)).limit(10))]
    return {"request_no": service.request_no, "complaint_no": complaint.comp_no if complaint else None,
            "customer_name": service.customer_name, "status": service.status, "entries": entries, "earlier_rejected": earlier}


@router.get("/{service_id}/history", response_model=list[ServiceHistoryEntry])
def service_history(service_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    service = _load_visible_service(db, service_id, user)
    rows = db.scalars(select(ServiceStatusLog).where(ServiceStatusLog.service_request_id == service.id).order_by(desc(ServiceStatusLog.created_at))).all()
    return [
        ServiceHistoryEntry(
            id=row.id,
            action=row.action,
            old_status=row.old_status,
            new_status=row.new_status,
            performed_by=row.performed_by,
            performed_by_name=_user_name(db, row.performed_by),
            performed_role=row.performed_role,
            remarks=row.remarks,
            metadata=_json_load(row.metadata_json, None),
            created_at=row.created_at,
        )
        for row in rows
    ]

@router.get("/{service_id}/documents", response_model=list[ServiceDocumentOut])
def list_documents(service_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    service = _load_visible_service(db, service_id, user)
    rows = db.scalars(select(ServiceDocument).where(ServiceDocument.service_request_id == service.id).order_by(desc(ServiceDocument.uploaded_at))).all()
    return [_doc_out(db, row) for row in rows]


@router.post("/{service_id}/documents/upload", response_model=ServiceOut)
async def upload_document(
    service_id: int,
    document_type: str = Form(...),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if _is_vendor(user) or _is_call_center(user) or _is_engineer(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Use the customer document link flow for customer documents")
    path = await save_upload(file, module="services")
    row = ServiceDocument(
        service_request_id=service.id,
        document_type=document_type,
        file_path=path,
        uploaded_by_type=_role(user),
        uploaded_by_user_id=user.id,
        uploaded_by_customer_name=None,
        status="Uploaded",
        uploaded_at=_now(),
    )
    db.add(row)
    _log_status(db, service, action="Document Uploaded", user=user, old_status=service.status, new_status=service.status, metadata={"document_type": document_type, "file_path": path})
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


@router.post("/{service_id}/documents/{document_id}/review", response_model=ServiceOut)
def review_document(service_id: int, document_id: int, body: ServiceDocumentReviewIn, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    service = _load_visible_service(db, service_id, user)
    if not _is_service_team(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Indcool Service can review documents")
    document = db.get(ServiceDocument, document_id)
    if document is None or document.service_request_id != service.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    old_status = service.status
    document.status = body.status
    document.reviewed_by = user.id
    document.reviewed_at = _now()
    document.review_remarks = body.remarks
    new_status = service.status
    if body.status in {"Reviewed", "Approved"} and customer_documents_approved(db, service):
        if service.status == "Admin Review Document":
            _enforce_transition(service.status, "Service Team Review")
            on_enter_service_team_review(db, service)
            service.status = "Service Team Review"
            service.status_date = _now()
            new_status = service.status
    _log_status(
        db,
        service,
        action="Document Reviewed",
        user=user,
        old_status=old_status,
        new_status=new_status,
        remarks=body.remarks,
        metadata={"document_id": document_id, "document_status": body.status},
    )
    db.commit()
    db.refresh(service)
    return _hydrate_service(db, service, user=user)


def _document_link_out(db: Session, service: ServiceRequest) -> ServiceDocumentLinkOut:
    upload_url = build_public_upload_url(service.document_access_token) if service.document_access_token else ""
    return ServiceDocumentLinkOut(
        service_request_id=service.id,
        upload_url=upload_url,
        customer_email=service.customer_email,
        document_request_sent_at=service.document_request_sent_at,
        status=service.status,
    )


def _ensure_document_access_token(service: ServiceRequest) -> str:
    if not service.document_access_token:
        service.document_access_token = _generate_access_token()
        service.ask_for_documents = True
    return service.document_access_token


@router.post("/{service_id}/documents/ensure-link", response_model=ServiceDocumentLinkOut)
def ensure_document_upload_link(
    service_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not _is_service_team(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Indcool Service can manage document upload links")
    _ensure_document_access_token(service)
    db.commit()
    db.refresh(service)
    return _document_link_out(db, service)


@router.post("/{service_id}/documents/resend-link", response_model=ServiceDocumentLinkOut)
def resend_document_upload_link(
    service_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not _is_service_team(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Indcool Service can resend document upload links")
    if not service.customer_email:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Customer email is required before resending upload link")
    _ensure_document_access_token(service)
    if not service.document_request_sent_at:
        service.document_request_sent_at = _now()
    service_closure.start_document_window(service)
    upload_url = build_public_upload_url(service.document_access_token)
    required_documents = _customer_document_types(db, service)
    order = db.get(Order, service.order_id) if service.order_id else None
    background_tasks.add_task(_send_document_link_email, service, upload_url, required_documents, order.customer_email if order else None)
    _log_status(
        db,
        service,
        action="Document Link Resent",
        user=user,
        old_status=service.status,
        new_status=service.status,
        metadata={
            "upload_url": upload_url,
            "required_documents": required_documents,
        },
    )
    db.commit()
    db.refresh(service)
    return _document_link_out(db, service)


@router.post("/{service_id}/documents/request-link", response_model=ServiceDocumentLinkOut)
def request_documents(
    service_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    service = _load_visible_service(db, service_id, user)
    if not _is_service_team(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Indcool Service can request documents")
    if not service.customer_email:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Customer email is required before sending document upload link")
    service.document_access_token = _generate_access_token()
    service.ask_for_documents = True
    service.document_request_sent_at = _now()
    service_closure.start_document_window(service)
    upload_url = build_public_upload_url(service.document_access_token)
    required_documents = _customer_document_types(db, service)
    order = db.get(Order, service.order_id) if service.order_id else None
    background_tasks.add_task(_send_document_link_email, service, upload_url, required_documents, order.customer_email if order else None)
    _log_status(
        db,
        service,
        action="Documents Requested",
        user=user,
        old_status=service.status,
        new_status=service.status,
        metadata={
            "upload_url": upload_url,
            "required_documents": _customer_document_types(db, service),
            "requested_by_host": str(request.base_url).rstrip("/"),
        },
    )
    db.commit()
    return _document_link_out(db, service)


@router.get("/public/{token}", response_model=ServicePublicDocumentContext)
def public_upload_context(token: str, db: Session = Depends(get_db)):
    service = db.scalar(select(ServiceRequest).where(ServiceRequest.document_access_token == token, ServiceRequest.deleted_at.is_(None)))
    if service is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Upload link not found")
    blocked = service_closure.upload_block_reason(db, service)
    if blocked:
        raise HTTPException(status.HTTP_410_GONE, blocked)
    order = db.get(Order, service.order_id) if service.order_id else None
    return ServicePublicDocumentContext(
        service_request_id=service.id,
        request_no=service.request_no,
        customer_name=service.customer_name,
        customer_email=service.customer_email,
        model_details=service.model_details,
        order_no=order.order_no if order else None,
        serial_no=service.serial_no,
        serial_no_locked=bool((service.serial_no or "").strip()),
        problem_description=service.problem_description,
        required_documents=_customer_document_types(db, service),
        status=service.status,
    )


@router.post("/public/{token}/upload", response_model=dict)
async def public_upload(
    token: str,
    document_type: str = Form(...),
    customer_name: str | None = Form(None),
    serial_no: str | None = Form(None),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    service = db.scalar(select(ServiceRequest).where(ServiceRequest.document_access_token == token, ServiceRequest.deleted_at.is_(None)))
    if service is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Upload link not found")
    blocked = service_closure.upload_block_reason(db, service)
    if blocked:
        raise HTTPException(status.HTTP_410_GONE, blocked)
    _validate_customer_document_upload(document_type, file)
    if serial_no and serial_no.strip() and not (service.serial_no or "").strip():
        _apply_customer_serial_to_service(db, service, serial_no)
    elif serial_no and serial_no.strip() and (service.serial_no or "").strip().lower() != serial_no.strip().lower():
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "A different serial number is already linked to this service request.",
        )
    path = await save_upload(file, module="services")
    old_status = service.status
    db.add(
        ServiceDocument(
            service_request_id=service.id,
            document_type=document_type,
            file_path=path,
            uploaded_by_type="customer",
            uploaded_by_customer_name=customer_name,
            status="Uploaded",
            uploaded_at=_now(),
        )
    )
    if service.status in {"New", "Service Team Review", "Rejected"}:
        service.status = "Admin Review Document"
        service.status_date = _now()
    _notify_service_team(
        db,
        service,
        title="Customer documents received",
        message=f"Customer uploaded {document_type} for {service.request_no}.",
        notification_type="customer_document_uploaded",
    )
    db.add(
        ServiceStatusLog(
            service_request_id=service.id,
            action="Customer Document Uploaded",
            old_status=old_status,
            new_status=service.status,
            performed_by=None,
            performed_role="customer",
            remarks=document_type,
            metadata_json=_json_dump({
                "document_type": document_type,
                "file_path": path,
                "serial_no": service.serial_no,
            }),
            created_at=_now(),
        )
    )
    db.commit()
    return {"ok": True, "service_request_id": service.id, "message": "Documents uploaded successfully"}


@router.get("/serials/lookup", response_model=SerialLookup)
def lookup_serial(serial_no: str = Query(..., min_length=1), db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if not (_is_service_team(user) or _is_call_center(user) or _is_engineer(user) or _is_vendor(user)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot look up serials")
    item = _find_order_item_by_serial(db, serial_no)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Serial number not found")
    context = _derive_service_context(db, item)
    order = context["order"]
    return SerialLookup(
        order_item_id=item.id,
        serial_no=item.serial_no or serial_no,
        serial_no_2=item.serial_no_2,
        item_name=None,
        item_code=item.item_code,
        order_no=order.order_no if order else None,
        customer_name=order.customer_name if order else None,
        customer_contact=order.customer_contact if order else None,
        pcb_warranty_date=context["pcb_warranty_date"],
        component_warranty_date=context["component_warranty_date"],
        machine_warranty_date=context["machine_warranty_date"],
        installation_status=item.installation_status,
        free_service_count=item.free_service_count,
        service_consume_count=item.service_consume_count,
    )
