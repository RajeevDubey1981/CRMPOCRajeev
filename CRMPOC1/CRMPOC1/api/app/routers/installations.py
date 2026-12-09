from datetime import date, datetime, timezone
from decimal import Decimal

from app.services.role_access import role_key as canonical_role_key, engineer_role_filter
from fastapi import APIRouter, Request, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import Response
from sqlalchemy import case, desc, func, or_, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import get_current_user
from app.models.installation import InstallationEngineerSerial, InstallationRequest
from app.models.complaint import Complaint
from app.models.order import Order, OrderConsigneeAddress, OrderItem
from app.services.order_installation_policy import require_order_installation
from app.models.item_master import ItemMaster
from app.models.payment import PaymentTransaction
from app.models.payment_approval import PaymentApprovalLog
from app.models.service import ServicePaymentRequest, ServiceRequest
from app.models.user import User
from app.models.vendor import Vendor
from app.schemas.installation import (
    BulkAssignRequest,
    BulkCancelRequest,
    InstallationEngineerAssignmentOption,
    InstallationEngineerSerialOut,
    InstallationCreate,
    InstallationBulkUpdateRequest,
    InstallationListItem,
    InstallationListResponse,
    InstallationOut,
    InstallationPaymentHistoryGroupItem,
    InstallationPaymentHistoryResponse,
    InstallationPaymentHistoryRequestItem,
    InstallationServiceUserAssignIn,
    InstallationServiceUserReturnIn,
    InstallationStatusUpdate,
    AdminInstallationPaymentUpdate,
    PaymentApprovalLogOut,
)
from app.services.engineer_assignment import get_engineer_assignment_options
from app.services.installation_stages import STAGE_STATUSES, stage_counts
from app.services.geo import canonical_state, clean_pincode
from app.services.file_service import read_upload_bytes, save_upload, to_public_upload_path
from app.services.role_access import is_operations_admin, is_system_admin
from app.services.service_access import (
    SERVICE_DESK_ROLES,
    can_assign_service_desk_user,
    is_service_desk_user,
)
from app.services.installation_workflow import (
    NON_VENDOR_SOURCES,
    callcenter_can_assign_engineer,
    document_upload_url,
    is_callcenter_source,
    is_vendor_assigned_engineer_workflow,
    log_installation_action,
    prepare_vendor_installation_for_engineer_workflow,
    resolve_order_context,
    return_installation_to_engineer_for_rework,
    supports_engineer_installation_workflow,
    sync_callcenter_order_item_on_completion,
)
from app.services.permissions import can_act_on
from app.services.serial_history import EVENT_TYPES, create_serial_history_event
from app.services.workflow_notifications import (
    notify_customer_installation_update,
    notify_engineer_installation_assigned,
    notify_payment_credited,
    notify_pooled_payment_credited,
)
from app.services.ledger_events import post_job_payout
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



def _block_changes_to_rejected(request: Request, db: Session = Depends(get_db)) -> None:
    """A rejected request is closed for good: it can be read, never changed."""
    installation_id = str(request.path_params.get("installation_id") or "")
    if request.method not in {"POST", "PUT", "PATCH"} or not installation_id.isdigit() or request.url.path.endswith("/reject"):
        return
    row = db.get(InstallationRequest, int(installation_id))
    if row is not None and row.rejected_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This installation request was rejected and is closed. A new request has to be registered.")


router = APIRouter(prefix="/api/installations", tags=["installations"], dependencies=[Depends(_block_changes_to_rejected)])

STATUSES = [
    "Pending", "Document Requested", "Admin Review Document", "Order Verified",
    "Submitted", "Assigned", "In Progress", "Serial Pending Verification",
    "Completion Pending Approval", "Installation Completed", "Payment Pending", "Completed", "Settlement Pending", "Settlement Approved",
    "Service Team Review", "Returned", "Rejected",
]

PAYMENT_TYPES = {"Cash", "UPI"}
PENDING_ASSIGNMENT_STATUSES = ("Assigned", "In Progress", "Payment Pending", "Settlement Pending")
SUCCESS_ASSIGNMENT_STATUSES = ("Completed", "Settlement Approved")
UNSUCCESS_ASSIGNMENT_STATUSES = ("Returned", "Rejected")


def _canonical_order_item_code(db: Session, order_item: OrderItem | None) -> str | None:
    if order_item is None:
        return None
    if order_item.item_id:
        master = db.get(ItemMaster, order_item.item_id)
        if master and master.item_code:
            return master.item_code
    return order_item.item_code


def _split_total_amount(total_amount: str, count: int) -> list[Decimal]:
    if count < 1:
        return []
    total_cents = int((Decimal(total_amount) * Decimal("100")).quantize(Decimal("1")))
    base_cents = total_cents // count
    remainder = total_cents % count
    return [
        Decimal(base_cents + (1 if idx < remainder else 0)) / Decimal("100")
        for idx in range(count)
    ]


def _payment_qr_view_url(inst: InstallationRequest) -> str | None:
    if inst.payment_qr_code_blob:
        return f"/api/installations/{inst.id}/payment-qr"
    return to_public_upload_path(inst.payment_qr_code_path)


def _validate_installation_request_allowed(db: Session, order_item_id: int | None) -> OrderItem:
    if order_item_id is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Installation request must be linked to an order item",
        )
    item = db.get(OrderItem, order_item_id)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order item not found")
    order = db.get(Order, item.order_id)
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    require_order_installation(order)
    if order.status != "Delivered":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Installation request can be raised only after the order is Delivered",
        )
    if not (order.oem_bill_no or "").strip():
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Installation request can be raised only after OEM Bill No is submitted",
        )
    return item


def _resolve_order_vendor(db: Session, inst: InstallationRequest) -> tuple[str | None, str | None]:
    """Resolve (order_no, vendor_name) for an InstallationRequest."""
    order_no, order_id = resolve_order_context(db, inst)
    if not order_id:
        return None, None
    order = db.get(Order, order_id)
    if order is None:
        return order_no, None
    vendor_name = None
    if order.vendor_id:
        v = db.get(Vendor, order.vendor_id)
        vendor_name = v.name_of_firm if v else None
    return order.order_no or order_no, vendor_name


def _complaint_map_for_order_items(db: Session, order_item_ids: set[int]) -> dict[int, tuple[int, str]]:
    if not order_item_ids:
        return {}
    rows = db.execute(
        select(Complaint.order_item_id, Complaint.id, Complaint.comp_no)
        .where(
            Complaint.order_item_id.in_(order_item_ids),
            Complaint.deleted_at.is_(None),
        )
        .order_by(desc(Complaint.created_at))
    ).all()
    mapped: dict[int, tuple[int, str]] = {}
    for row in rows:
        if row.order_item_id and row.order_item_id not in mapped:
            mapped[row.order_item_id] = (row.id, row.comp_no)
    return mapped


def _list_row(
    db: Session,
    inst: InstallationRequest,
    order_map: dict[int, Order],
    order_item_map: dict[int, OrderItem],
    vendor_map: dict[int, str],
    complaint_map: dict[int, tuple[int, str]] | None = None,
    orders_by_id: dict[int, Order] | None = None,
    group_counts: dict[tuple[str, str, str], tuple[int, int]] | None = None,
    group_stages: dict[tuple[str, str, str], dict[str, int]] | None = None,
) -> InstallationListItem:
    engineer_name = None
    if inst.assigned_engineer:
        u = db.get(User, inst.assigned_engineer)
        engineer_name = u.name if u else None
    service_user_name = None
    if inst.assigned_service_user_id:
        u = db.get(User, inst.assigned_service_user_id)
        service_user_name = u.name if u else None
    approved_by_name = None
    if inst.settlement_approved_by:
        u = db.get(User, inst.settlement_approved_by)
        approved_by_name = u.name if u else None
    payment_recorded_by_name = None
    if inst.payment_recorded_by:
        u = db.get(User, inst.payment_recorded_by)
        payment_recorded_by_name = u.name if u else None
    order_item = order_item_map.get(inst.order_item_id)
    order = order_map.get(inst.order_item_id)
    if order is None and inst.order_id:
        order = (orders_by_id or {}).get(inst.order_id)
    order_no = order.order_no if order else None
    vendor_name = vendor_map.get(order.vendor_id) if order and order.vendor_id else None
    item_code = _canonical_order_item_code(db, order_item)
    group_key = (
        item_code or "-",
        order_no or "-",
        vendor_name or "-",
    )
    pending_count, completed_count = (group_counts or {}).get(group_key, (None, None))
    stages_here = (group_stages or {}).get(group_key)
    complaint_id = None
    complaint_no = None
    if inst.order_item_id and complaint_map:
        complaint_id, complaint_no = complaint_map.get(inst.order_item_id, (None, None))
    return InstallationListItem(
        id=inst.id,
        source=inst.source or "vendor",
        order_item_id=inst.order_item_id,
        item_code=item_code,
        customer_name=inst.customer_name,
        contact_number=inst.contact_number,
        product_name=inst.product_name,
        order_no=order_no,
        vendor_name=vendor_name,
        serial_no=inst.serial_no,
        serial_no_2=inst.serial_no_2,
        status=inst.status,
        request_date=inst.request_date,
        installation_date=inst.installation_date,
        assigned_engineer=inst.assigned_engineer,
        assigned_engineer_name=engineer_name,
        assigned_service_user_id=inst.assigned_service_user_id,
        assigned_service_user_name=service_user_name,
        needs_service_team=(
            inst.assigned_service_user_id is None
            and inst.engineer_entered_serial_no is not None
            and inst.status not in CLOSED_STATUSES
        ),
        settlement_approved_by_name=approved_by_name,
        admin_approval_remark=inst.admin_approval_remark,
        payment_amount_requested=float(inst.payment_amount_requested) if inst.payment_amount_requested is not None else None,
        payment_type_requested=inst.payment_type_requested,
        payment_qr_code_path=_payment_qr_view_url(inst),
        payment_qr_code_filename=inst.payment_qr_code_filename,
        payment_proof_file_path=to_public_upload_path(inst.payment_proof_file_path),
        complaint_id=complaint_id,
        complaint_no=complaint_no,
        group_pending_count=pending_count,
        group_completed_count=completed_count,
        group_stage_counts=stage_counts(stages_here) if stages_here is not None else None,
    )


#: Roles that can see the bank account details Admin pays an engineer's wages into -- payment
#: chain stages plus the two system-admin-like roles, never the service desk/manager roles that
#: approve earlier in the chain without needing to see where the money actually goes.
_BANK_DETAILS_VIEWER_ROLES = {"accounts", "audit", "admin", "incool", "sub_admin"}

#: Accounts and Audit aren't operations-admin-like roles (they don't get that broader power
#: anywhere else in installations) -- but they are two real stages in the installation payment
#: chain, so they need to reach the stage-approval branch below.
_INSTALLATION_PAYMENT_STAGE_ROLES = {"accounts", "audit"}


def _can_act_on_installation_payment_stage(user: User) -> bool:
    return is_operations_admin(user) or canonical_role_key(user.role) in _INSTALLATION_PAYMENT_STAGE_ROLES


def _hydrate(db: Session, inst: InstallationRequest, viewer: User | None = None) -> dict:
    engineer_name = None
    engineer_user = None
    if inst.assigned_engineer:
        u = db.get(User, inst.assigned_engineer)
        engineer_name = u.name if u else None
        engineer_user = u
    service_user_name = None
    if inst.assigned_service_user_id:
        u = db.get(User, inst.assigned_service_user_id)
        service_user_name = u.name if u else None
    approved_by_name = None
    if inst.settlement_approved_by:
        u = db.get(User, inst.settlement_approved_by)
        approved_by_name = u.name if u else None
    payment_recorded_by_name = None
    if inst.payment_recorded_by:
        u = db.get(User, inst.payment_recorded_by)
        payment_recorded_by_name = u.name if u else None
    order_no, vendor_name = _resolve_order_vendor(db, inst)
    complaint_id = inst.complaint_id
    complaint_no = None
    if complaint_id:
        complaint = db.get(Complaint, complaint_id)
        if complaint is not None:
            complaint_no = complaint.comp_no
    elif inst.order_item_id:
        complaint = db.scalar(
            select(Complaint)
            .where(Complaint.order_item_id == inst.order_item_id, Complaint.deleted_at.is_(None))
            .order_by(desc(Complaint.created_at))
        )
        if complaint is not None:
            complaint_id = complaint.id
            complaint_no = complaint.comp_no
    from app.services.installation_workflow import (
        build_installation_completion_proofs,
        serials_belong_to_item,
        resolve_order_item_serial_count,
    )

    order_item = db.get(OrderItem, inst.order_item_id) if inst.order_item_id else None
    consignee = None
    if order_item and order_item.consignee_address_id:
        consignee = db.scalar(select(OrderConsigneeAddress).where(
            OrderConsigneeAddress.id == order_item.consignee_address_id,
            OrderConsigneeAddress.order_id == order_item.order_id,
        ))
    item_code = _canonical_order_item_code(db, order_item)
    item_serial_count = resolve_order_item_serial_count(db, order_item)
    completion_proofs = build_installation_completion_proofs(db, inst)
    work_report_file_path_2 = next(
        (proof["file_path"] for proof in completion_proofs if proof["slot"] == 2),
        None,
    )
    payment_approval_logs = db.scalars(
        select(PaymentApprovalLog)
        .where(PaymentApprovalLog.module == "installations", PaymentApprovalLog.entity_id == inst.id)
        .order_by(desc(PaymentApprovalLog.created_at))
    ).all()
    show_bank_details = (
        engineer_user is not None
        and viewer is not None
        and canonical_role_key(viewer.role) in _BANK_DETAILS_VIEWER_ROLES
    )
    # The engineer must read the serials off the machine, so the order's own serials never reach
    # their login; they only get the yes/no answers worked out here.
    hide_order_serials = viewer is not None and canonical_role_key(viewer.role) == "engineer"
    expected = [order_item.serial_no, order_item.serial_no_2] if order_item else []
    entered = [s for s in (inst.serial_no, inst.serial_no_2) if (s or "").strip()]
    serial_mismatch = bool(entered) and any((s or "").strip() for s in expected) and not serials_belong_to_item(order_item, *entered)
    review_note = inst.serial_review_note
    if review_note and serials_belong_to_item(order_item, inst.engineer_entered_serial_no, inst.engineer_entered_serial_no_2):
        review_note = None
    return {
        "consignee": consignee,
        **{k: getattr(inst, k) for k in (
            "id", "source", "customer_name", "contact_number", "customer_email", "address", "pincode", "state", "district",
            "order_id", "order_item_id", "product_name",
            "serial_no", "serial_no_2",
            "request_date", "assigned_engineer", "assigned_service_user_id", "status", "installation_date",
            "work_report", "work_report_file_path", "settlement_approved_by",
            "payment_type_requested", "payment_qr_code_path", "payment_qr_code_filename", "payment_proof_file_path", "payment_requested_at",
            "payment_type_paid", "payment_recorded_at", "payment_recorded_by",
            "payment_approval_status", "payment_approval_stage", "payment_approval_stage_label",
            "payment_approval_step", "payment_approval_total_steps", "payment_next_approver_role",
            "document_request_sent_at", "order_verified_at", "rejected_at",
            "engineer_entered_serial_no", "engineer_entered_serial_no_2", "serial_verified_at",
            "admin_billing_type", "admin_approval_remark", "admin_approved_at",
            "engineer_site_remarks", "engineer_serials_submitted_at",
            "parent_installation_id", "payment_reference", "payment_paid_on",
            "created_at", "updated_at",
        )},
        "engineer_bank_account_holder_name": engineer_user.bank_account_holder_name if show_bank_details else None,
        "engineer_bank_name": engineer_user.bank_name if show_bank_details else None,
        "engineer_bank_account_number": engineer_user.bank_account_number if show_bank_details else None,
        "engineer_bank_ifsc": engineer_user.bank_ifsc if show_bank_details else None,
        # The serial(s) the vendor's order actually assigned to this unit -- distinct from serial_no/
        # serial_no_2 above, which is what the engineer has typed/scanned. Lets the engineer-facing editor
        # tell a genuine serial mismatch (scanned something other than what the order expects) from an
        # ordinary first-time entry, without a separate lookup.
        "order_item_serial_no": order_item.serial_no if order_item and not hide_order_serials else None,
        "order_item_serial_no_2": order_item.serial_no_2 if order_item and not hide_order_serials else None,
        "serial_mismatch": serial_mismatch,
        # Chasing a wrong serial is the Service Team's job; the engineer only hears when it is right.
        "serial_review_note": None if hide_order_serials else review_note,
        "serials_on_order": not review_note,
        "payment_amount_requested": float(inst.payment_amount_requested) if inst.payment_amount_requested is not None else None,
        "payment_amount_paid": float(inst.payment_amount_paid) if inst.payment_amount_paid is not None else None,
        "work_report_file_path": to_public_upload_path(inst.work_report_file_path),
        "work_report_file_path_2": work_report_file_path_2,
        "item_serial_count": item_serial_count,
        "completion_proofs": completion_proofs,
        "payment_qr_code_path": _payment_qr_view_url(inst),
        "payment_qr_code_filename": inst.payment_qr_code_filename,
        "payment_proof_file_path": to_public_upload_path(inst.payment_proof_file_path),
        "engineer_serials": [
            InstallationEngineerSerialOut(
                id=row.id,
                line_no=row.line_no,
                serial_no=row.serial_no,
                serial_no_2=row.serial_no_2,
                observation=row.observation,
                unit_status=row.unit_status,
                verification_status=row.verification_status,
                admin_remark=row.admin_remark,
                verified_at=row.verified_at,
                submitted_at=row.submitted_at,
            )
            for row in db.scalars(
                select(InstallationEngineerSerial)
                .where(InstallationEngineerSerial.installation_request_id == inst.id)
                .order_by(InstallationEngineerSerial.line_no, InstallationEngineerSerial.id)
            ).all()
        ],
        "order_no": order_no,
        "vendor_name": vendor_name,
        "assigned_engineer_name": engineer_name,
        "assigned_service_user_name": service_user_name,
        "settlement_approved_by_name": approved_by_name,
        "payment_recorded_by_name": payment_recorded_by_name,
        "payment_approval_history": [
            PaymentApprovalLogOut(
                id=row.id,
                module=row.module,
                entity_id=row.entity_id,
                stage_key=row.stage_key,
                stage_label=row.stage_label,
                stage_level=row.stage_level,
                total_stages=row.total_stages,
                decision=row.decision,
                approved_by_user_id=row.approved_by_user_id,
                approved_by_name=(db.get(User, row.approved_by_user_id).name if row.approved_by_user_id and db.get(User, row.approved_by_user_id) else None),
                approver_role=row.approver_role,
                remarks=row.remarks,
                created_at=row.created_at,
            )
            for row in payment_approval_logs
        ],
        "complaint_id": complaint_id,
        "complaint_no": complaint_no,
        "item_code": item_code,
        "document_upload_url": document_upload_url(inst),
    }


def _apply_payment_transition(
    db: Session,
    inst: InstallationRequest,
    *,
    requested_status: str,
    actor: User,
    installation_date: str | None,
    payment_amount: str | None = None,
    payment_type: str | None = None,
    payment_reference: str | None = None,
    payment_paid_on: str | None = None,
    payment_qr_code_path: str | None = None,
    payment_qr_code_blob: bytes | None = None,
    payment_qr_code_filename: str | None = None,
    payment_qr_code_content_type: str | None = None,
    payment_qr_code_size_bytes: int | None = None,
) -> str:
    normalized_payment_type = (payment_type or "").strip() or None
    if normalized_payment_type is not None and normalized_payment_type not in PAYMENT_TYPES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment type must be Cash or UPI")

    if requested_status == "Completed" and canonical_role_key(actor.role) == "engineer":
        if not installation_date:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Installation date is required when status is Completed")
        if payment_amount in (None, ""):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment Amount is required when status is Completed")
        try:
            requested_amount = float(payment_amount)
        except (TypeError, ValueError):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment Amount must be a valid number")
        if requested_amount < 0:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment Amount cannot be negative")
        if normalized_payment_type is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment Type is required when status is Completed")
        if normalized_payment_type == "UPI" and not payment_qr_code_blob:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "QR Code is required when payment type is UPI")

        inst.payment_amount_requested = requested_amount
        inst.payment_type_requested = normalized_payment_type
        if payment_qr_code_blob:
            inst.payment_qr_code_blob = payment_qr_code_blob
            inst.payment_qr_code_filename = payment_qr_code_filename
            inst.payment_qr_code_content_type = payment_qr_code_content_type
            inst.payment_qr_code_size_bytes = payment_qr_code_size_bytes
            inst.payment_qr_code_path = None
        inst.payment_requested_at = datetime.now(timezone.utc)
        request_stages = installation_payment_approval_stages(requested_amount)
        payload = approval_stage_payload(first_payment_stage(request_stages).key, request_stages)
        inst.payment_approval_status = "Pending"
        inst.payment_approval_stage = payload["payment_approval_stage"]
        inst.payment_approval_stage_label = payload["payment_approval_stage_label"]
        inst.payment_approval_step = payload["payment_approval_step"]
        inst.payment_approval_total_steps = payload["payment_approval_total_steps"]
        inst.payment_next_approver_role = payload["payment_next_approver_role"]
        return "Payment Pending"

    if requested_status == "Completed" and is_operations_admin(actor) and inst.status == "Payment Pending":
        if payment_amount in (None, "") and inst.payment_amount_requested is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment Amount is required to complete payment")
        effective_amount = float(payment_amount) if payment_amount not in (None, "") else float(inst.payment_amount_requested)
        effective_type = normalized_payment_type or inst.payment_type_requested
        if effective_type is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment Type is required to complete payment")
        normalized_reference = (payment_reference or inst.payment_reference or "").strip()
        if not normalized_reference:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment reference / UTR is required to complete payment")
        effective_paid_on = payment_paid_on or (inst.payment_paid_on.isoformat() if inst.payment_paid_on else None)
        if not effective_paid_on:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Paid on date is required to complete payment")
        try:
            paid_on_date = date.fromisoformat(effective_paid_on)
        except ValueError:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Paid on date must be a valid date")
        # The account this pays into is the engineer's own, on file in their profile -- never
        # re-typed here. No account on file means there's nothing to pay into yet.
        engineer = db.get(User, inst.assigned_engineer) if inst.assigned_engineer else None
        if engineer is None or not (engineer.bank_account_number or "").strip():
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "This engineer has no bank account details on file. Add them (Users -> Edit) before paying.",
            )

        inst.payment_amount_requested = effective_amount
        inst.payment_amount_paid = effective_amount
        inst.payment_type_requested = effective_type
        inst.payment_type_paid = effective_type
        inst.payment_reference = normalized_reference
        inst.payment_paid_on = paid_on_date
        if payment_qr_code_blob:
            inst.payment_qr_code_blob = payment_qr_code_blob
            inst.payment_qr_code_filename = payment_qr_code_filename
            inst.payment_qr_code_content_type = payment_qr_code_content_type
            inst.payment_qr_code_size_bytes = payment_qr_code_size_bytes
            inst.payment_qr_code_path = None
        inst.payment_recorded_at = datetime.now(timezone.utc)
        inst.payment_recorded_by = actor.id
        return "Completed"

    return requested_status


def _create_payment_transaction(
    db: Session,
    *,
    rows: list[InstallationRequest],
    actor: User,
    payment_type: str,
) -> PaymentTransaction:
    total_amount = sum(float(row.payment_amount_paid or row.payment_amount_requested or 0) for row in rows)
    engineer_ids = {row.assigned_engineer for row in rows if row.assigned_engineer}
    transaction = PaymentTransaction(
        payment_type=payment_type,
        total_amount=total_amount,
        request_count=len(rows),
        recorded_by_user_id=actor.id,
        engineer_user_id=next(iter(engineer_ids)) if len(engineer_ids) == 1 else None,
    )
    db.add(transaction)
    db.flush()
    for row in rows:
        row.payment_transaction_id = transaction.id
    post_job_payout(
        db,
        engineer_user_id=transaction.engineer_user_id,
        amount=float(transaction.total_amount),
        description=f"Installation payout ({len(rows)} unit(s))",
        source_id=transaction.id,
    )
    return transaction


def _sync_order_completion_state(db: Session, inst: InstallationRequest) -> None:
    sync_callcenter_order_item_on_completion(db, inst)
    if not inst.order_item_id or inst.status != "Completed":
        return
    item = db.get(OrderItem, inst.order_item_id)
    if item is None:
        return
    item.installation_status = "Completed"
    order = db.get(Order, item.order_id)
    if order is None:
        return
    remaining = db.scalar(
        select(func.count())
        .select_from(OrderItem)
        .where(
            OrderItem.order_id == order.id,
            OrderItem.installation_status != "Completed",
        )
    ) or 0
    if remaining == 0:
        order.status = "Completed"


#: closed/dead-end statuses -- an installation in one of these is done either way, so it never counts
#: toward "needs a Service Team member" even if nobody was ever formally assigned one.
CLOSED_STATUSES = ("Completed", "Cancelled", "Settlement Approved", "Rejected")


def _needs_service_team_clause():
    return (
        InstallationRequest.assigned_service_user_id.is_(None),
        InstallationRequest.engineer_entered_serial_no.is_not(None),
        InstallationRequest.status.notin_(CLOSED_STATUSES),
    )


@router.get("", response_model=InstallationListResponse)
def list_installations(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=500),
    status_filter: str | None = Query(None, alias="status"),
    stage: str | None = None,
    search: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    order_id: int | None = Query(None),
    needs_service_team: bool = False,
    service_user_id: int | None = Query(None, description="Filter by assigned Service Team member; 0 means unassigned"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not can_act_on(db, user, "installations", "can_view", None):
        return InstallationListResponse(items=[], total=0, page=page, per_page=per_page)

    stmt = select(InstallationRequest).where(InstallationRequest.status.notin_(("Returned - Location Not Verified", "Return Location Verified", "Return Approved - Closed")))

    # Call-center requests stay on the complaint workflow until an engineer is assigned.
    if canonical_role_key(user.role) != "engineer":
        stmt = stmt.where(
            or_(
                func.lower(InstallationRequest.source) != "callcenter",
                InstallationRequest.assigned_engineer.is_not(None),
            )
        )

    # Engineers only ever see installation requests assigned to them.
    if canonical_role_key(user.role) == "engineer":
        stmt = stmt.where(InstallationRequest.assigned_engineer == user.id)
    elif is_service_desk_user(user):
        stmt = stmt.where(InstallationRequest.assigned_service_user_id == user.id)

    # Captured here, before the optional filters below narrow `stmt` further, so the "Needs Service
    # Team" chip's own count always reflects the true backlog under this role's visibility -- not
    # collapsed to 0 by the very filter the chip itself toggles.
    role_scoped_stmt = stmt
    needs_service_team_count = db.scalar(
        select(func.count()).select_from(
            role_scoped_stmt.where(*_needs_service_team_clause()).with_only_columns(InstallationRequest.id).order_by(None).subquery()
        )
    ) or 0

    if needs_service_team:
        stmt = stmt.where(*_needs_service_team_clause())

    if service_user_id is not None:
        stmt = stmt.where(
            InstallationRequest.assigned_service_user_id.is_(None)
            if service_user_id == 0
            else InstallationRequest.assigned_service_user_id == service_user_id
        )

    if order_id is not None:
        item_ids_subq = select(OrderItem.id).where(OrderItem.order_id == order_id)
        stmt = stmt.where(
            (InstallationRequest.order_id == order_id)
            | InstallationRequest.order_item_id.in_(item_ids_subq)
        )
    if status_filter and status_filter in STATUSES:
        stmt = stmt.where(InstallationRequest.status == status_filter)
    if search and search.strip():
        # Find matching orders once in SQL, covering both direct order links and
        # older requests linked through an order item without duplicating rows.
        term = search.strip().replace("/", "//").replace("%", "/%").replace("_", "/_")
        like = f"%{term}%"
        matching_orders = select(Order.id).where(Order.order_no.ilike(like, escape="/"))
        matching_items = select(OrderItem.id).where(OrderItem.order_id.in_(matching_orders))
        stmt = stmt.where(
            InstallationRequest.customer_name.ilike(like, escape="/") |
            InstallationRequest.contact_number.ilike(like, escape="/") |
            InstallationRequest.product_name.ilike(like, escape="/") |
            InstallationRequest.serial_no.ilike(like, escape="/") |
            InstallationRequest.serial_no_2.ilike(like, escape="/") |
            InstallationRequest.engineer_entered_serial_no.ilike(like, escape="/") |
            InstallationRequest.engineer_entered_serial_no_2.ilike(like, escape="/") |
            InstallationRequest.address.ilike(like, escape="/") |
            InstallationRequest.district.ilike(like, escape="/") |
            InstallationRequest.state.ilike(like, escape="/") |
            InstallationRequest.pincode.ilike(like, escape="/") |
            InstallationRequest.order_id.in_(matching_orders) |
            InstallationRequest.order_item_id.in_(matching_items)
        )
    if date_from:
        stmt = stmt.where(InstallationRequest.request_date >= date_from)
    if date_to:
        stmt = stmt.where(InstallationRequest.request_date <= date_to)

    # the stage chips count everything the other filters let through, so they stay put while one stage is picked
    pre_stage_ids_subq = stmt.with_only_columns(InstallationRequest.id).order_by(None).subquery()
    if stage and stage in STAGE_STATUSES:
        stmt = stmt.where(InstallationRequest.status.in_(STAGE_STATUSES[stage]))

    filtered_ids_subq = stmt.with_only_columns(InstallationRequest.id).order_by(None).subquery()
    stmt = stmt.order_by(desc(InstallationRequest.request_date))

    total = db.scalar(select(func.count()).select_from(filtered_ids_subq)) or 0
    rows = db.scalars(stmt.offset((page - 1) * per_page).limit(per_page)).all()

    # Batch-resolve order/vendor lookups for the page (avoid N+1)
    order_item_ids = {r.order_item_id for r in rows if r.order_item_id}
    direct_order_ids = {r.order_id for r in rows if r.order_id}
    order_map: dict[int, Order] = {}
    order_item_map: dict[int, OrderItem] = {}
    orders_by_id: dict[int, Order] = {}
    if order_item_ids:
        items = db.scalars(select(OrderItem).where(OrderItem.id.in_(order_item_ids))).all()
        order_item_map = {item.id: item for item in items}
        order_ids = {i.order_id for i in items}
        orders_by_id = {
            o.id: o for o in db.scalars(select(Order).where(Order.id.in_(order_ids))).all()
        } if order_ids else {}
        for i in items:
            order_map[i.id] = orders_by_id.get(i.order_id)
    if direct_order_ids:
        for order in db.scalars(select(Order).where(Order.id.in_(direct_order_ids))).all():
            orders_by_id[order.id] = order

    vendor_ids = {o.vendor_id for o in list(order_map.values()) + list(orders_by_id.values()) if o and o.vendor_id}
    vendor_map: dict[int, str] = {}
    if vendor_ids:
        for v in db.scalars(select(Vendor).where(Vendor.id.in_(vendor_ids))).all():
            vendor_map[v.id] = v.name_of_firm

    status_counts = {
        s: int(n or 0)
        for s, n in db.execute(
            select(InstallationRequest.status, func.count(InstallationRequest.id))
            .join(pre_stage_ids_subq, pre_stage_ids_subq.c.id == InstallationRequest.id)
            .group_by(InstallationRequest.status)
        ).all()
    }
    group_stages: dict[tuple[str, str, str], dict[str, int]] = {}
    for item_code, order_no, vendor_name, st, n in db.execute(
        select(
            func.coalesce(OrderItem.item_code, "-"),
            func.coalesce(Order.order_no, "-"),
            func.coalesce(Vendor.name_of_firm, "-"),
            InstallationRequest.status,
            func.count(InstallationRequest.id),
        )
        .select_from(InstallationRequest)
        .join(pre_stage_ids_subq, pre_stage_ids_subq.c.id == InstallationRequest.id)
        .outerjoin(OrderItem, OrderItem.id == InstallationRequest.order_item_id)
        .outerjoin(Order, Order.id == func.coalesce(OrderItem.order_id, InstallationRequest.order_id))
        .outerjoin(Vendor, Vendor.id == Order.vendor_id)
        .group_by(
            func.coalesce(OrderItem.item_code, "-"), func.coalesce(Order.order_no, "-"), func.coalesce(Vendor.name_of_firm, "-"),
            InstallationRequest.status,
        )
    ).all():
        slot = group_stages.setdefault((item_code or "-", order_no or "-", vendor_name or "-"), {})
        slot[st] = slot.get(st, 0) + int(n or 0)

    group_counts: dict[tuple[str, str, str], tuple[int, int]] = {}
    group_rows = db.execute(
        select(
            func.coalesce(ItemMaster.item_code, OrderItem.item_code, "-"),
            func.coalesce(Order.order_no, "-"),
            func.coalesce(Vendor.name_of_firm, "-"),
            func.sum(case((InstallationRequest.status == "Completed", 0), else_=1)),
            func.sum(case((InstallationRequest.status == "Completed", 1), else_=0)),
        )
        .select_from(InstallationRequest)
        .join(filtered_ids_subq, filtered_ids_subq.c.id == InstallationRequest.id)
        .outerjoin(OrderItem, OrderItem.id == InstallationRequest.order_item_id)
        .outerjoin(ItemMaster, ItemMaster.id == OrderItem.item_id)
        .outerjoin(Order, Order.id == func.coalesce(OrderItem.order_id, InstallationRequest.order_id))
        .outerjoin(Vendor, Vendor.id == Order.vendor_id)
        .group_by(
            func.coalesce(ItemMaster.item_code, OrderItem.item_code, "-"),
            func.coalesce(Order.order_no, "-"),
            func.coalesce(Vendor.name_of_firm, "-"),
        )
    ).all()
    for item_code, order_no, vendor_name, pending_count, completed_count in group_rows:
        group_counts[(item_code or "-", order_no or "-", vendor_name or "-")] = (
            int(pending_count or 0),
            int(completed_count or 0),
        )

    complaint_map = _complaint_map_for_order_items(db, order_item_ids)

    return InstallationListResponse(
        items=[
            _list_row(db, inst, order_map, order_item_map, vendor_map, complaint_map, orders_by_id, group_counts, group_stages)
            for inst in rows
        ],
        total=total,
        page=page,
        per_page=per_page,
        stage_counts=stage_counts(status_counts),
        needs_service_team_count=needs_service_team_count,
    )


@router.get("/payment-history", response_model=InstallationPaymentHistoryResponse)
def payment_history(
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=200),
    search: str | None = None,
    engineer: str | None = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not (is_system_admin(user) or can_act_on(db, user, "payments", "can_view", None)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot view payment history")

    if search:
        like = f"%{search.strip()}%"
        installation_txn_ids = set(db.scalars(
            select(InstallationRequest.payment_transaction_id)
            .where(
                InstallationRequest.payment_transaction_id.is_not(None),
                InstallationRequest.customer_name.ilike(like) |
                InstallationRequest.product_name.ilike(like) |
                InstallationRequest.serial_no.ilike(like),
            )
        ).all())
        service_txn_ids = set(db.scalars(
            select(ServicePaymentRequest.payment_transaction_id)
            .join(ServiceRequest, ServiceRequest.id == ServicePaymentRequest.service_request_id)
            .where(
                ServicePaymentRequest.payment_transaction_id.is_not(None),
                ServiceRequest.customer_name.ilike(like) |
                ServiceRequest.model_details.ilike(like) |
                ServiceRequest.serial_no.ilike(like) |
                ServiceRequest.request_no.ilike(like),
            )
        ).all())
        txn_ids = installation_txn_ids | service_txn_ids
        stmt = select(PaymentTransaction).where(PaymentTransaction.id.in_(txn_ids or {-1}))
    else:
        stmt = select(PaymentTransaction)
    if engineer and engineer.strip():
        engineer_like = f"%{engineer.strip()}%"
        stmt = (
            stmt
            .join(User, PaymentTransaction.engineer_user_id == User.id)
            .where(User.name.ilike(engineer_like) | User.email.ilike(engineer_like))
        )
    stmt = stmt.order_by(desc(PaymentTransaction.recorded_at))

    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.offset((page - 1) * per_page).limit(per_page)).all()

    transaction_ids = [row.id for row in rows]
    linked_installations = db.scalars(
        select(InstallationRequest).where(InstallationRequest.payment_transaction_id.in_(transaction_ids))
    ).all() if transaction_ids else []
    linked_services = db.scalars(
        select(ServicePaymentRequest).where(ServicePaymentRequest.payment_transaction_id.in_(transaction_ids))
    ).all() if transaction_ids else []

    order_item_ids = {r.order_item_id for r in linked_installations if r.order_item_id}
    order_item_map: dict[int, OrderItem] = {}
    order_map: dict[int, Order] = {}
    if order_item_ids:
        items = db.scalars(select(OrderItem).where(OrderItem.id.in_(order_item_ids))).all()
        order_item_map = {item.id: item for item in items}
        order_ids = {i.order_id for i in items}
        orders_by_id = {
            o.id: o for o in db.scalars(select(Order).where(Order.id.in_(order_ids))).all()
        } if order_ids else {}
        for item in items:
            order_map[item.id] = orders_by_id.get(item.order_id)

    linked_by_transaction: dict[int, list[InstallationRequest]] = {}
    for installation in linked_installations:
        linked_by_transaction.setdefault(installation.payment_transaction_id, []).append(installation)
    linked_services_by_transaction: dict[int, list[ServicePaymentRequest]] = {}
    service_ids = {row.service_request_id for row in linked_services}
    services_by_id = {row.id: row for row in db.scalars(select(ServiceRequest).where(ServiceRequest.id.in_(service_ids))).all()} if service_ids else {}
    for payment_request in linked_services:
        linked_services_by_transaction.setdefault(payment_request.payment_transaction_id, []).append(payment_request)

    items: list[InstallationPaymentHistoryGroupItem] = []
    for txn in rows:
        recorded_by_name = None
        if txn.recorded_by_user_id:
            recorded_by = db.get(User, txn.recorded_by_user_id)
            recorded_by_name = recorded_by.name if recorded_by else None
        engineer_name = None
        if txn.engineer_user_id:
            engineer = db.get(User, txn.engineer_user_id)
            engineer_name = engineer.name if engineer else None
        request_items: list[InstallationPaymentHistoryRequestItem] = []
        for inst in linked_by_transaction.get(txn.id, []):
            order_item = order_item_map.get(inst.order_item_id)
            order = order_map.get(inst.order_item_id)
            request_items.append(InstallationPaymentHistoryRequestItem(
                id=inst.id,
                source_type="installation",
                order_no=order.order_no if order else None,
                item_code=_canonical_order_item_code(db, order_item),
                customer_name=inst.customer_name,
                installation_date=inst.installation_date,
                requested_amount=float(inst.payment_amount_requested) if inst.payment_amount_requested is not None else None,
                paid_amount=float(inst.payment_amount_paid) if inst.payment_amount_paid is not None else None,
                status=inst.status,
                payment_proof_file_path=to_public_upload_path(inst.payment_proof_file_path),
            ))
        for payment_request in linked_services_by_transaction.get(txn.id, []):
            service = services_by_id.get(payment_request.service_request_id)
            if service is None:
                continue
            request_items.append(InstallationPaymentHistoryRequestItem(
                id=service.id,
                source_type="service",
                order_no=service.request_no,
                item_code=service.model_details,
                customer_name=service.customer_name,
                installation_date=payment_request.processed_at,
                requested_amount=float(payment_request.total_requested_amount) if payment_request.total_requested_amount is not None else None,
                paid_amount=float(payment_request.approved_amount) if payment_request.approved_amount is not None else None,
                status=service.status,
                payment_proof_file_path=to_public_upload_path(payment_request.payment_proof_file_path),
            ))
        items.append(InstallationPaymentHistoryGroupItem(
            id=txn.id,
            payment_type=txn.payment_type,
            total_amount=float(txn.total_amount),
            request_count=txn.request_count,
            recorded_at=txn.recorded_at,
            recorded_by_name=recorded_by_name,
            engineer_name=engineer_name,
            requests=request_items,
        ))

    return InstallationPaymentHistoryResponse(items=items, total=total, page=page, per_page=per_page)


@router.get("/engineer-assignment-options", response_model=list[InstallationEngineerAssignmentOption])
def engineer_assignment_options(
    address: str | None = Query(None, max_length=600, description="The customer's address: the nearest engineers come first"),
    pincode: str | None = Query(None, max_length=10),
    state: str | None = Query(None, max_length=100),
    district: str | None = Query(None, max_length=100),
    category: str | None = Query(None, max_length=100, description="The item category of the job: engineers who work on it come first"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if canonical_role_key(user.role) == "engineer":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Engineers cannot assign installation requests")
    if not (
        can_act_on(db, user, "installations", "can_view", None)
        or can_act_on(db, user, "services", "can_view", None)
        or can_act_on(db, user, "complaints", "can_view", None)
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot view engineer assignment options")
    try:
        pincode, state = clean_pincode(pincode), canonical_state(state)
    except ValueError:
        pincode = state = None
    return get_engineer_assignment_options(db, address, pincode, state, " ".join((district or "").split()) or None, category)


@router.get("/lookup/service-users")
def installation_service_user_lookup(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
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
    options = [{"id": row.id, "name": row.name, "email": row.email, "phone": row.phone} for row in rows]
    # Admin/Service Manager can assign to themselves too, not only to a desk-role account -- add them
    # to their own list if a bare desk role didn't already put them there.
    if not any(o["id"] == user.id for o in options):
        options.insert(0, {"id": user.id, "name": f"{user.name} (you)", "email": user.email, "phone": user.phone})
    return options


@router.post("", response_model=InstallationOut, status_code=status.HTTP_201_CREATED)
def create_installation(
    body: InstallationCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not can_act_on(db, user, "installations", "can_create", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot create installation requests")

    role = canonical_role_key(user.role)
    requested_source = (body.source or "").lower()
    # Not every installation traces back to a real vendor order -- a call-center-raised one never did,
    # and neither does one logged by hand (Service Manager/Admin) or one that'll eventually come from the
    # website. All three share the same shape: customer/address typed in directly, an order link optional
    # rather than required. Only an actual role=="callcenter" caller is trusted to pick this path with no
    # explicit source (defaults to "callcenter" for them); anyone else must say which of the three they
    # mean, so a careless create() call can never silently land as source="vendor" again.
    if role == "callcenter" and not requested_source:
        requested_source = "callcenter"
    non_vendor_create = requested_source in NON_VENDOR_SOURCES

    if non_vendor_create:
        order = db.get(Order, body.order_id) if body.order_id else None
        if body.order_id and (order is None or order.deleted_at is not None):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
        if order is not None:
            require_order_installation(order)
        inst = InstallationRequest(
            source=requested_source,
            created_by=user.id,
            customer_name=body.customer_name,
            contact_number=body.contact_number,
            customer_email=body.customer_email,
            address=body.address,
            pincode=body.pincode,
            state=body.state,
            district=body.district,
            order_id=body.order_id,
            product_name=body.product_name,
            request_date=body.request_date or datetime.now(timezone.utc),
            status="Pending",
        )
        if order is not None:
            inst.customer_name = order.customer_name or inst.customer_name
            inst.contact_number = order.customer_contact or inst.contact_number
            # Keep the call-center-entered email as primary — fill in from the order only when empty.
            inst.customer_email = inst.customer_email or order.customer_email
            inst.address = order.customer_address or inst.address
        db.add(inst)
        db.flush()
        log_installation_action(
            db,
            inst,
            action=f"Installation Request Created ({requested_source.capitalize()})",
            user=user,
            new_status=inst.status,
            metadata={"order_id": inst.order_id, "source": requested_source},
        )
        db.commit()
        db.refresh(inst)
        return InstallationOut(**_hydrate(db, inst, viewer=user))

    _validate_installation_request_allowed(db, body.order_item_id)
    order_item = db.get(OrderItem, body.order_item_id) if body.order_item_id else None

    inst = InstallationRequest(
        source="vendor",
        customer_name=body.customer_name,
        contact_number=body.contact_number,
        customer_email=body.customer_email,
        address=body.address,
        pincode=body.pincode,
        state=body.state,
        district=body.district,
        order_id=order_item.order_id if order_item else None,
        order_item_id=body.order_item_id,
        product_name=body.product_name,
        request_date=body.request_date or datetime.now(timezone.utc),
        status="Pending",
    )
    db.add(inst)
    db.flush()
    if inst.serial_no:
        create_serial_history_event(
            db,
            serial_no=inst.serial_no,
            serial_no_2=inst.serial_no_2,
            order_item_id=inst.order_item_id,
            event_type=EVENT_TYPES["INSTALLATION"],
            event_subtype="REQUEST_CREATED",
            event_at=inst.request_date,
            performed_by_user_id=user.id,
            performed_by_name=user.name,
            source_table="installation_requests",
            source_id=inst.id,
            title="Installation request created",
            description=f"Installation request {inst.id} created with status {inst.status}.",
            metadata={"status": inst.status, "product_name": inst.product_name},
        )
    db.commit()
    db.refresh(inst)
    return InstallationOut(**_hydrate(db, inst, viewer=user))


@router.post("/bulk-assign")
def bulk_assign(
    body: BulkAssignRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Assign (or re-assign) engineers to one or more installation requests in a single call.

    Each pair may target a row by installation_id or order_item_id. Rows not currently in
    Submitted or Assigned status are skipped (not overwritten) rather than failing the batch.
    """
    if not can_act_on(db, user, "installations", "can_edit", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot assign installation requests")
    if canonical_role_key(user.role) == "engineer":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Engineers cannot assign installation requests")

    if not body.assignments:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No assignments provided")

    engineer_ids = {a.engineer_id for a in body.assignments}
    engineers = {
        u.id: u for u in db.scalars(
            select(User).where(User.id.in_(engineer_ids), engineer_role_filter(User.role))
        ).all()
    }
    invalid_engineer_ids = sorted(engineer_ids - engineers.keys())
    if invalid_engineer_ids:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Invalid engineer id(s): {invalid_engineer_ids}",
        )

    assigned: list[int] = []
    not_found: list[dict] = []
    skipped_wrong_status: list[dict] = []
    engineer_assignments: dict[int, list[int]] = {}
    engineer_order_nos: dict[int, set[str]] = {}

    for pair in body.assignments:
        if pair.installation_id is not None:
            inst = db.get(InstallationRequest, pair.installation_id)
        elif pair.order_item_id is not None:
            inst = db.scalar(
                select(InstallationRequest).where(InstallationRequest.order_item_id == pair.order_item_id)
            )
        else:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Each assignment must specify installation_id or order_item_id",
            )

        if inst is None:
            not_found.append({"installation_id": pair.installation_id, "order_item_id": pair.order_item_id})
            continue
        # Same Service-Desk ownership scoping _load_visible applies to every other installation
        # endpoint -- not just the call-center-sourced branch below (security review).
        if is_service_desk_user(user) and inst.assigned_service_user_id != user.id:
            skipped_wrong_status.append({"installation_id": inst.id, "status": "not assigned to you"})
            continue
        assignable_statuses = ("Submitted", "Assigned")
        if is_callcenter_source(inst):
            if not callcenter_can_assign_engineer(inst):
                skipped_wrong_status.append({"installation_id": inst.id, "status": inst.status})
                continue
        elif inst.status not in assignable_statuses:
            skipped_wrong_status.append({"installation_id": inst.id, "status": inst.status})
            continue

        inst.assigned_engineer = pair.engineer_id
        inst.status = "Assigned"
        prepare_vendor_installation_for_engineer_workflow(db, inst, actor=user)
        assigned.append(inst.id)
        engineer_assignments.setdefault(pair.engineer_id, []).append(inst.id)
        _sync_complaint_engineer(db, inst, pair.engineer_id)
        order_no, _ = resolve_order_context(db, inst)
        if order_no:
            engineer_order_nos.setdefault(pair.engineer_id, set()).add(order_no)
        elif inst.order_item_id:
            item = db.get(OrderItem, inst.order_item_id)
            if item is not None:
                order = db.get(Order, item.order_id)
                if order and order.order_no:
                    engineer_order_nos.setdefault(pair.engineer_id, set()).add(order.order_no)

    db.commit()

    for engineer_id, installation_ids in engineer_assignments.items():
        engineer = engineers.get(engineer_id)
        if engineer is not None:
            notify_engineer_installation_assigned(
                background_tasks,
                engineer=engineer,
                installation_ids=installation_ids,
                order_nos=sorted(engineer_order_nos.get(engineer_id, set())),
            )

    return {
        "assigned": assigned,
        "not_found": not_found,
        "skipped_wrong_status": skipped_wrong_status,
    }


def _cancel_one(db: Session, inst: InstallationRequest) -> None:
    """Revert a single InstallationRequest to its pre-submission state: delete the request
    and reset its linked OrderItem to "Not Requested" with no consignee selection.
    Caller must have already validated inst.status is Submitted or Assigned.
    """
    if inst.order_item_id is not None:
        item = db.get(OrderItem, inst.order_item_id)
        if item is not None:
            item.installation_status = "Not Requested"
            item.consignee_address_id = None
    db.delete(inst)


@router.post("/bulk-cancel", status_code=status.HTTP_200_OK)
def bulk_cancel(
    body: BulkCancelRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Cancel (revert) multiple installation requests in one call. Each must be in
    Submitted or Assigned status (before work starts); others are skipped, not failed.
    """
    if not can_act_on(db, user, "installations", "can_edit", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot cancel installation requests")
    if canonical_role_key(user.role) == "engineer":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Engineers cannot cancel installation requests")

    if not body.installation_ids:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No installation ids provided")

    cancelled: list[int] = []
    not_found: list[int] = []
    skipped_wrong_status: list[dict] = []

    for inst_id in body.installation_ids:
        inst = db.get(InstallationRequest, inst_id)
        if inst is None:
            not_found.append(inst_id)
            continue
        if inst.status not in ("Submitted", "Assigned"):
            skipped_wrong_status.append({"installation_id": inst.id, "status": inst.status})
            continue
        _cancel_one(db, inst)
        cancelled.append(inst_id)

    db.commit()

    return {
        "cancelled": cancelled,
        "not_found": not_found,
        "skipped_wrong_status": skipped_wrong_status,
    }


@router.post("/{installation_id}/cancel", status_code=status.HTTP_200_OK)
def cancel_submission(
    installation_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Revert a vendor's submission back to its original open state: allowed while status
    is "Submitted" or "Assigned" (i.e. before work has actually started). Deletes the
    InstallationRequest and unlocks the linked OrderItem back to "Not Requested" so the
    vendor can re-select it. Not allowed once work is "In Progress" or later.
    """
    inst = db.get(InstallationRequest, installation_id)
    if inst is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Installation request not found")
    if not can_act_on(db, user, "installations", "can_edit", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot cancel installation requests")
    if canonical_role_key(user.role) == "engineer":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Engineers cannot cancel installation requests")
    if inst.status not in ("Submitted", "Assigned"):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Can only cancel requests still in Submitted or Assigned status (before work starts)",
        )

    _cancel_one(db, inst)
    db.commit()
    return {"message": "Submission cancelled", "installation_id": installation_id}


def _sync_complaint_engineer(db: Session, inst: InstallationRequest, engineer_id: int | None) -> None:
    """Keeps Complaint.assigned_engineer in step with InstallationRequest.assigned_engineer whenever
    the installation has a linked complaint -- the complaint's own "Assigned engineer" field reads
    complaint.assigned_engineer directly (ComplaintDetail.jsx), not the installation's copy, so every
    place that sets inst.assigned_engineer must also call this or that field goes stale."""
    if not inst.complaint_id:
        return
    complaint = db.get(Complaint, inst.complaint_id)
    if complaint is not None and complaint.assigned_engineer != engineer_id:
        complaint.assigned_engineer = engineer_id


def _load_visible(db: Session, user: User, inst_id: int) -> InstallationRequest:
    inst = db.get(InstallationRequest, inst_id)
    if inst is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Installation request not found")
    # A role with a stage of its own in the payment chain (Accounts, Audit, Sub Admin, Service,
    # Service Manager) can open any installation even without the separately-ticked "installations"
    # module permission on its Role card -- same reasoning as the payment-stage action check below.
    if not can_act_on(db, user, "installations", "can_view", None) and not _can_act_on_installation_payment_stage(user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Installation request not found")
    if canonical_role_key(user.role) == "engineer" and inst.assigned_engineer != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Installation request not found")
    if is_service_desk_user(user) and inst.assigned_service_user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Installation request not found")
    return inst


def _require_active_installation_service_user(db: Session, service_user_id: int) -> User:
    target = db.get(User, service_user_id)
    if (
        target is None
        or target.deleted_at is not None
        or not target.is_active
        or (target.role or "").strip().lower() not in SERVICE_DESK_ROLES
    ):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Selected service user is not active")
    return target


@router.post("/{installation_id}/assign-service-user", response_model=InstallationOut)
def assign_installation_service_user(
    installation_id: int,
    body: InstallationServiceUserAssignIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    inst = _load_visible(db, user, installation_id)
    if not can_assign_service_desk_user(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin or Service Manager can assign service users")
    if inst.status in {"Completed", "Settlement Approved", "Rejected"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Closed installation requests cannot be assigned to a service user")
    # Whoever can assign at all (Admin/Service Manager) can always claim it for themselves, even though
    # their own role isn't one of the desk-only roles that a *target* normally has to be.
    target = user if body.service_user_id == user.id else _require_active_installation_service_user(db, body.service_user_id)
    old_status = inst.status
    previous_id = inst.assigned_service_user_id
    inst.assigned_service_user_id = target.id
    log_installation_action(
        db,
        inst,
        action="Service User Assigned",
        user=user,
        old_status=old_status,
        new_status=inst.status,
        remarks=body.remarks,
        metadata={
            "service_user_id": target.id,
            "previous_service_user_id": previous_id,
        },
    )
    db.commit()
    db.refresh(inst)
    return InstallationOut(**_hydrate(db, inst, viewer=user))


@router.post("/{installation_id}/return-to-service-manager", response_model=InstallationOut)
def return_installation_to_service_manager(
    installation_id: int,
    body: InstallationServiceUserReturnIn,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    inst = _load_visible(db, user, installation_id)
    if not is_service_desk_user(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Service users can return requests to the manager")
    if inst.assigned_service_user_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This installation request is not assigned to you")
    old_status = inst.status
    inst.assigned_service_user_id = None
    log_installation_action(
        db,
        inst,
        action="Returned to Service Manager",
        user=user,
        old_status=old_status,
        new_status=inst.status,
        remarks=body.remarks,
    )
    db.commit()
    db.refresh(inst)
    return InstallationOut(**_hydrate(db, inst, viewer=user))


@router.get("/{installation_id}", response_model=InstallationOut)
def get_installation(
    installation_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    inst = _load_visible(db, user, installation_id)
    if prepare_vendor_installation_for_engineer_workflow(db, inst, actor=user):
        db.commit()
        db.refresh(inst)
    return InstallationOut(**_hydrate(db, inst, viewer=user))


@router.get("/{installation_id}/payment-qr")
def get_installation_payment_qr(
    installation_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    inst = _load_visible(db, user, installation_id)
    if not is_operations_admin(user) and canonical_role_key(user.role) != "engineer":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot view payment QR codes")
    if not inst.payment_qr_code_blob:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Payment QR code not found")
    return Response(
        content=inst.payment_qr_code_blob,
        media_type=inst.payment_qr_code_content_type or "application/octet-stream",
        headers={
            "Content-Disposition": f'inline; filename="{inst.payment_qr_code_filename or "payment-qr"}"'
        },
    )


@router.put("/{installation_id}", response_model=InstallationOut)
def update_installation(
    installation_id: int,
    body: InstallationStatusUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    inst = _load_visible(db, user, installation_id)
    if not can_act_on(db, user, "installations", "can_edit", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot edit installation requests")

    data = body.model_dump(exclude_unset=True)
    # Status changes have their own workflow (serial verification, payment chain, etc.) in the
    # dedicated /status endpoint -- this one is for the plain detail fields only (security review).
    if data.get("status") is not None and data["status"] != inst.status:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Use the status endpoint to change the installation's status")
    data.pop("status", None)
    for field, value in data.items():
        setattr(inst, field, value)
    db.commit()
    db.refresh(inst)
    return InstallationOut(**_hydrate(db, inst, viewer=user))


@router.patch("/{installation_id}/payment-amount", response_model=InstallationOut)
def admin_update_installation_payment_amount(
    installation_id: int,
    body: AdminInstallationPaymentUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if not is_operations_admin(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admin can update payment amounts")
    inst = _load_visible(db, user, installation_id)
    data = body.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No payment fields provided")

    for payment_type_field in ("payment_type_requested", "payment_type_paid"):
        if payment_type_field in data:
            normalized = (data[payment_type_field] or "").strip()
            if normalized not in PAYMENT_TYPES:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment type must be Cash or UPI")
            data[payment_type_field] = normalized

    for amount_field in ("payment_amount_requested", "payment_amount_paid"):
        if amount_field in data and data[amount_field] is not None and data[amount_field] < 0:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Payment amount cannot be negative")

    for field, value in data.items():
        setattr(inst, field, value)
    if "payment_amount_paid" in data and data["payment_amount_paid"] is not None:
        inst.payment_recorded_at = datetime.now(timezone.utc)
        inst.payment_recorded_by = user.id
        if inst.payment_transaction_id:
            transaction = db.get(PaymentTransaction, inst.payment_transaction_id)
            if transaction is not None:
                transaction.total_amount = data["payment_amount_paid"]
                if data.get("payment_type_paid"):
                    transaction.payment_type = data["payment_type_paid"]
                transaction.recorded_by_user_id = user.id
                transaction.recorded_at = datetime.now(timezone.utc)
    elif inst.payment_transaction_id and data.get("payment_type_paid"):
        transaction = db.get(PaymentTransaction, inst.payment_transaction_id)
        if transaction is not None:
            transaction.payment_type = data["payment_type_paid"]
    db.commit()
    db.refresh(inst)
    return InstallationOut(**_hydrate(db, inst, viewer=user))


@router.put("/{installation_id}/status", response_model=InstallationOut)
async def update_status(
    installation_id: int,
    background_tasks: BackgroundTasks,
    new_status: str = Form(...),
    assigned_engineer: int | None = Form(None),
    installation_date: str | None = Form(None),
    work_report: str | None = Form(None),
    document: UploadFile | None = File(None),
    settlement_approved_by: int | None = Form(None),
    payment_amount: str | None = Form(None),
    payment_type: str | None = Form(None),
    payment_reference: str | None = Form(None),
    payment_paid_on: str | None = Form(None),
    qr_code: UploadFile | None = File(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    # Engineer-only pseudo-status: sends the job back to admin/Incool for reassignment
    # (status -> "Submitted", engineer unassigned) rather than a real lifecycle state.
    if new_status == "Send Back to Admin":
        inst = _load_visible(db, user, installation_id)
        if canonical_role_key(user.role) != "engineer":
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only engineers can send a job back to admin")
        if inst.status != "Assigned":
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "Can only send back to admin while status is still Assigned (before work starts)",
            )
        inst.status = "Submitted"
        inst.assigned_engineer = None
        _sync_complaint_engineer(db, inst, None)
        db.commit()
        db.refresh(inst)
        return InstallationOut(**_hydrate(db, inst, viewer=user))

    if new_status not in STATUSES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid status")

    inst = _load_visible(db, user, installation_id)
    # Same bypass as _load_visible just above: a payment-chain role acting on its own stage
    # (Payment Pending -> Completed/Rejected/Returned) doesn't need the general "installations"
    # can_edit permission -- being one of that chain's stages already is the authorization.
    payment_stage_bypass = (
        _can_act_on_installation_payment_stage(user)
        and inst.status == "Payment Pending"
        and new_status in {"Completed", "Rejected", "Returned"}
    )
    if not can_act_on(db, user, "installations", "can_edit", None) and not payment_stage_bypass:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot edit this installation request")
    if canonical_role_key(user.role) == "engineer" and is_vendor_assigned_engineer_workflow(inst):
        prepare_vendor_installation_for_engineer_workflow(db, inst, actor=user)
    if canonical_role_key(user.role) == "engineer" and assigned_engineer is not None and assigned_engineer != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Engineers cannot reassign installation requests")
    if (
        supports_engineer_installation_workflow(inst)
        and not inst.serial_verified_at
        and new_status in {"Installation Completed", "Completed", "Payment Pending", "Settlement Pending", "Settlement Approved"}
    ):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Installation requires serial verification before completion",
        )
    if (
        supports_engineer_installation_workflow(inst)
        and inst.serial_verified_at
        and canonical_role_key(user.role) == "engineer"
        and new_status == "Completed"
        and inst.status != "Payment Pending"
    ):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Use complete installation and payment request actions for assigned installations",
        )

    old_status = inst.status
    if (
        is_operations_admin(user)
        and new_status in {"Returned", "Rejected"}
        and inst.status != "Payment Pending"
        and supports_engineer_installation_workflow(inst)
        and inst.assigned_engineer
    ):
        reject_stage = "payment" if inst.status == "Payment Pending" else "completion"
        if work_report:
            inst.admin_approval_remark = work_report.strip()
        inst.status = return_installation_to_engineer_for_rework(inst, reject_stage=reject_stage)
        log_installation_action(
            db,
            inst,
            action="Returned to Engineer" if new_status == "Returned" else "Completion Rejected",
            user=user,
            old_status=old_status,
            new_status=inst.status,
            remarks=work_report,
        )
        db.commit()
        db.refresh(inst)
        return InstallationOut(**_hydrate(db, inst, viewer=user))

    doc_path = None
    if (
        document is not None
        and document.filename
        and is_operations_admin(user)
        and inst.status == "Payment Pending"
        and new_status == "Completed"
        and not is_system_admin(user)
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin can upload payment proof")
    if document is not None and document.filename:
        doc_path = await save_upload(document, module="installations")
    if canonical_role_key(user.role) == "engineer" and new_status == "Completed" and not doc_path and not inst.work_report_file_path:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Upload Document is required when status is Completed")
    effective_payment_type = (payment_type or "").strip() or inst.payment_type_requested
    if (
        is_operations_admin(user)
        and new_status == "Completed"
        and inst.status == "Payment Pending"
        and is_system_admin(user)
        and effective_payment_type == "UPI"
        and not doc_path
        and not inst.payment_proof_file_path
    ):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Upload Payment Proof / Document is required when payment type is UPI")
    qr_blob = None
    qr_filename = None
    qr_content_type = None
    qr_size_bytes = None
    if qr_code is not None and qr_code.filename:
        qr_blob, qr_filename, qr_content_type, qr_size_bytes = await read_upload_bytes(qr_code, reencode_images=False)

    if _can_act_on_installation_payment_stage(user) and inst.status == "Payment Pending" and new_status in {"Completed", "Rejected", "Returned"}:
        payment_stages = installation_payment_approval_stages(float(inst.payment_amount_requested) if inst.payment_amount_requested is not None else None)
        ensure_current_stage_approver(user, inst.payment_approval_stage, payment_stages)
        admin_bypass = is_system_admin(user)
        effective_stage_key = "admin" if admin_bypass else inst.payment_approval_stage
        resolve_payment_stage_actions(
            db,
            module="installations",
            entity_id=inst.id,
        )
        if new_status in {"Rejected", "Returned"}:
            if not (work_report or "").strip():
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Remarks are required when rejecting a payment request")
            record_payment_approval(
                db,
                module="installations",
                entity_id=inst.id,
                stage_key=effective_stage_key,
                decision="Rejected",
                user=user,
                remarks=work_report,
                stages=payment_stages,
            )
            back_to = None if admin_bypass else previous_stage(inst.payment_approval_stage, payment_stages)
            if new_status == "Returned" and back_to is not None:
                # A Return always goes back exactly one step to whoever approved it last, never
                # all the way to the engineer from partway through the chain -- only the first
                # stage (Service Team) returning it has nowhere earlier to go but the engineer.
                payload = approval_stage_payload(back_to.key, payment_stages)
                inst.payment_approval_status = "Pending"
                inst.payment_approval_stage = payload["payment_approval_stage"]
                inst.payment_approval_stage_label = payload["payment_approval_stage_label"]
                inst.payment_approval_step = payload["payment_approval_step"]
                inst.payment_approval_total_steps = payload["payment_approval_total_steps"]
                inst.payment_next_approver_role = payload["payment_next_approver_role"]
                log_installation_action(
                    db,
                    inst,
                    action=f"Payment Returned to {back_to.label}",
                    user=user,
                    old_status=old_status,
                    new_status=inst.status,
                    remarks=work_report,
                    metadata={"returned_to": back_to.key},
                )
                notify_payment_stage(
                    db,
                    module="installations",
                    entity_id=inst.id,
                    title=f"Installation #{inst.id}",
                    href=f"/installations/{inst.id}",
                    entity_status=inst.status,
                    stage_key=inst.payment_approval_stage,
                    occurred_at=datetime.now(timezone.utc),
                    stages=payment_stages,
                )
                db.commit()
                db.refresh(inst)
                return InstallationOut(**_hydrate(db, inst, viewer=user))

            inst.payment_approval_status = "Rejected"
            inst.status = return_installation_to_engineer_for_rework(inst, reject_stage="payment")
            log_installation_action(
                db,
                inst,
                action="Payment Rejected",
                user=user,
                old_status=old_status,
                new_status=inst.status,
                remarks=work_report,
            )
            db.commit()
            db.refresh(inst)
            return InstallationOut(**_hydrate(db, inst, viewer=user))

        record_payment_approval(
            db,
            module="installations",
            entity_id=inst.id,
            stage_key=effective_stage_key,
            decision="Approved",
            user=user,
            remarks=work_report,
            stages=payment_stages,
        )
        if not admin_bypass and not is_final_stage(inst.payment_approval_stage, payment_stages):
            following_stage = next_stage(inst.payment_approval_stage, payment_stages)
            payload = approval_stage_payload(following_stage.key if following_stage else None, payment_stages)
            inst.payment_approval_status = "Pending"
            inst.payment_approval_stage = payload["payment_approval_stage"]
            inst.payment_approval_stage_label = payload["payment_approval_stage_label"]
            inst.payment_approval_step = payload["payment_approval_step"]
            inst.payment_approval_total_steps = payload["payment_approval_total_steps"]
            inst.payment_next_approver_role = payload["payment_next_approver_role"]
            if payment_amount not in (None, ""):
                inst.payment_amount_requested = float(payment_amount)
            if effective_payment_type:
                inst.payment_type_requested = effective_payment_type
            log_installation_action(
                db,
                inst,
                action="Payment Stage Approved",
                user=user,
                old_status=old_status,
                new_status=inst.status,
                remarks=work_report,
                metadata={"next_stage": inst.payment_approval_stage},
            )
            notify_payment_stage(
                db,
                module="installations",
                entity_id=inst.id,
                title=f"Installation {inst.id}",
                href=f"/installations/{inst.id}",
                entity_status=inst.status,
                stage_key=inst.payment_approval_stage,
                occurred_at=datetime.now(timezone.utc),
                stages=payment_stages,
            )
            db.commit()
            db.refresh(inst)
            return InstallationOut(**_hydrate(db, inst, viewer=user))

    inst.status = _apply_payment_transition(
        db,
        inst,
        requested_status=new_status,
        actor=user,
        installation_date=installation_date,
        payment_amount=payment_amount,
        payment_type=payment_type,
        payment_reference=payment_reference,
        payment_paid_on=payment_paid_on,
        payment_qr_code_path=None,
        payment_qr_code_blob=qr_blob,
        payment_qr_code_filename=qr_filename,
        payment_qr_code_content_type=qr_content_type,
        payment_qr_code_size_bytes=qr_size_bytes,
    )
    if assigned_engineer is not None:
        inst.assigned_engineer = assigned_engineer
        if inst.status in {"Submitted", "Assigned"}:
            inst.status = "Assigned"
        prepare_vendor_installation_for_engineer_workflow(db, inst, actor=user)
        _sync_complaint_engineer(db, inst, assigned_engineer)
    if installation_date:
        inst.installation_date = datetime.fromisoformat(installation_date)
    if work_report is not None:
        inst.work_report = work_report
    if doc_path:
        if (
            is_system_admin(user)
            and old_status == "Payment Pending"
            and new_status == "Completed"
            and effective_payment_type == "UPI"
        ):
            inst.payment_proof_file_path = doc_path
        else:
            inst.work_report_file_path = doc_path
    if settlement_approved_by is not None:
        inst.settlement_approved_by = settlement_approved_by
    if qr_blob:
        inst.payment_qr_code_blob = qr_blob
        inst.payment_qr_code_filename = qr_filename
        inst.payment_qr_code_content_type = qr_content_type
        inst.payment_qr_code_size_bytes = qr_size_bytes
        inst.payment_qr_code_path = None
    if (
        is_operations_admin(user)
        and inst.status == "Completed"
        and inst.payment_recorded_at
        and not inst.payment_transaction_id
        and old_status == "Payment Pending"
    ):
        inst.payment_approval_status = "Approved"
        inst.payment_approval_stage = "admin"
        inst.payment_approval_stage_label = "Completed"
        inst.payment_next_approver_role = None
        _create_payment_transaction(
            db,
            rows=[inst],
            actor=user,
            payment_type=inst.payment_type_paid or inst.payment_type_requested or "Cash",
        )
        engineer = db.get(User, inst.assigned_engineer) if inst.assigned_engineer else None
        if engineer is not None:
            notify_payment_credited(
                background_tasks,
                payee_email=engineer.email,
                payee_name=engineer.name,
                module="installation",
                label=f"#{inst.id}",
                amount=float(inst.payment_amount_paid or inst.payment_amount_requested or 0),
                payment_type=inst.payment_type_paid or inst.payment_type_requested,
                payment_reference=inst.payment_reference,
                payment_paid_on=inst.payment_paid_on,
            )
    if old_status != "Payment Pending" and inst.status == "Payment Pending":
        notify_payment_stage(
            db,
            module="installations",
            entity_id=inst.id,
            title=f"Installation {inst.id}",
            href=f"/installations/{inst.id}",
            entity_status=inst.status,
            stage_key=inst.payment_approval_stage,
            occurred_at=inst.payment_requested_at,
        )
    _sync_order_completion_state(db, inst)

    if inst.serial_no:
        create_serial_history_event(
            db,
            serial_no=inst.serial_no,
            serial_no_2=inst.serial_no_2,
            order_item_id=inst.order_item_id,
            event_type=EVENT_TYPES["INSTALLATION"],
            event_subtype=f"STATUS_{new_status.upper().replace(' ', '_')}",
            event_at=inst.installation_date or datetime.now(timezone.utc),
            performed_by_user_id=user.id,
            performed_by_name=user.name,
            source_table="installation_requests",
            source_id=inst.id + 1000000,
            title="Installation status updated",
            description=f"Installation request {inst.id} updated to {new_status}.",
            remarks=work_report,
            metadata={"status": new_status, "document_path": doc_path},
        )

    db.commit()
    db.refresh(inst)
    linked_order = None
    if inst.order_item_id:
        item = db.get(OrderItem, inst.order_item_id)
        if item is not None:
            linked_order = db.get(Order, item.order_id)
    if linked_order is not None:
        notify_customer_installation_update(
            background_tasks,
            order=linked_order,
            installation=inst,
            old_status=old_status,
            new_status=inst.status,
        )
    if assigned_engineer is not None and inst.status == "Assigned":
        engineer = db.get(User, assigned_engineer)
        if engineer is not None:
            notify_engineer_installation_assigned(
                background_tasks,
                engineer=engineer,
                installation_ids=[inst.id],
                order_nos=[linked_order.order_no] if linked_order and linked_order.order_no else [],
            )
    return InstallationOut(**_hydrate(db, inst, viewer=user))


@router.post("/bulk-status-update", response_model=list[InstallationOut])
async def bulk_update_status(
    background_tasks: BackgroundTasks,
    installation_ids: str = Form(...),
    new_status: str = Form(...),
    installation_date: str | None = Form(None),
    work_report: str | None = Form(None),
    payment_amount: str | None = Form(None),
    payment_type: str | None = Form(None),
    payment_reference: str | None = Form(None),
    payment_paid_on: str | None = Form(None),
    settlement_approved_by: int | None = Form(None),
    assigned_engineer: int | None = Form(None),
    service_user_id: int | None = Form(None),
    document: UploadFile | None = File(None),
    qr_code: UploadFile | None = File(None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if new_status not in STATUSES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid status")
    if not can_act_on(db, user, "installations", "can_edit", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot edit installation requests")

    try:
        parsed_ids = [int(raw.strip()) for raw in installation_ids.split(",") if raw.strip()]
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid installation id list")
    if not parsed_ids:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No installation requests selected")

    rows = [_load_visible(db, user, installation_id) for installation_id in parsed_ids]
    old_status_by_id = {row.id: row.status for row in rows}  # for the payment-idempotency check below
    if assigned_engineer is not None and canonical_role_key(user.role) == "engineer":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Engineers cannot reassign installation requests")
    item_codes = {
        ((_canonical_order_item_code(db, db.get(OrderItem, row.order_item_id)) if row.order_item_id else None) or "").strip()
        or "UNASSIGNED"
        for row in rows
    }
    if len(item_codes) > 1:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Bulk editing is allowed only within the same Item Code group")
    service_user = None
    if service_user_id is not None:
        if not can_assign_service_desk_user(user):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin or Service Manager can assign service users")
        service_user = _require_active_installation_service_user(db, service_user_id)

    qr_blob = None
    qr_filename = None
    qr_content_type = None
    qr_size_bytes = None
    if qr_code is not None and qr_code.filename:
        qr_blob, qr_filename, qr_content_type, qr_size_bytes = await read_upload_bytes(qr_code, reencode_images=False)
    doc_path = None
    if (
        document is not None
        and document.filename
        and is_operations_admin(user)
        and new_status == "Completed"
        and not is_system_admin(user)
        and any(row.status == "Payment Pending" for row in rows)
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin can upload payment proof")
    if document is not None and document.filename:
        doc_path = await save_upload(document, module="installations")
    if (
        canonical_role_key(user.role) == "engineer"
        and new_status == "Completed"
        and not doc_path
        and any(not row.work_report_file_path for row in rows)
    ):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Upload Document is required when status is Completed")
    if is_operations_admin(user) and new_status == "Completed":
        missing_upi_proof = any(
            row.status == "Payment Pending"
            and is_system_admin(user)
            and ((payment_type or "").strip() or row.payment_type_requested) == "UPI"
            and not row.payment_proof_file_path
            for row in rows
        )
        if missing_upi_proof and not doc_path:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Upload Payment Proof / Document is required when payment type is UPI")

    bulk_admin_paid_amounts: dict[int, Decimal] = {}
    if (
        is_operations_admin(user)
        and new_status == "Completed"
        and payment_amount not in (None, "")
    ):
        payment_pending_rows = [row for row in rows if row.status == "Payment Pending"]
        split_amounts = _split_total_amount(payment_amount, len(payment_pending_rows))
        bulk_admin_paid_amounts = {
            row.id: split_amounts[idx]
            for idx, row in enumerate(payment_pending_rows)
        }

    updated: list[InstallationOut] = []
    for inst in rows:
        inst.status = _apply_payment_transition(
            db,
            inst,
            requested_status=new_status,
            actor=user,
            installation_date=installation_date,
            payment_amount=None if inst.id in bulk_admin_paid_amounts else payment_amount,
            payment_type=payment_type,
            payment_reference=payment_reference,
            payment_paid_on=payment_paid_on,
            payment_qr_code_path=None,
            payment_qr_code_blob=qr_blob,
            payment_qr_code_filename=qr_filename,
            payment_qr_code_content_type=qr_content_type,
            payment_qr_code_size_bytes=qr_size_bytes,
        )
        if inst.id in bulk_admin_paid_amounts:
            inst.payment_amount_paid = bulk_admin_paid_amounts[inst.id]
        if assigned_engineer is not None:
            inst.assigned_engineer = assigned_engineer
            if inst.status in {"Submitted", "Assigned"}:
                inst.status = "Assigned"
            prepare_vendor_installation_for_engineer_workflow(db, inst, actor=user)
            _sync_complaint_engineer(db, inst, assigned_engineer)
        if installation_date:
            inst.installation_date = datetime.fromisoformat(installation_date)
        if work_report is not None:
            inst.work_report = work_report
        if doc_path:
            if is_system_admin(user) and (inst.status == "Payment Pending" or new_status == "Completed"):
                inst.payment_proof_file_path = doc_path
            else:
                inst.work_report_file_path = doc_path
        if settlement_approved_by is not None:
            inst.settlement_approved_by = settlement_approved_by
        if service_user is not None:
            inst.assigned_service_user_id = service_user.id
        if qr_blob:
            inst.payment_qr_code_blob = qr_blob
            inst.payment_qr_code_filename = qr_filename
            inst.payment_qr_code_content_type = qr_content_type
            inst.payment_qr_code_size_bytes = qr_size_bytes
            inst.payment_qr_code_path = None
        updated.append(InstallationOut(**_hydrate(db, inst, viewer=user)))

    if is_operations_admin(user) and new_status == "Completed":
        completed_rows = [
            inst for inst in rows
            if inst.status == "Completed"
            and inst.payment_recorded_at
            and not inst.payment_transaction_id
            and old_status_by_id.get(inst.id) == "Payment Pending"
        ]
        if completed_rows:
            _create_payment_transaction(
                db,
                rows=completed_rows,
                actor=user,
                payment_type=completed_rows[0].payment_type_paid or completed_rows[0].payment_type_requested or "Cash",
            )
            payee_groups: dict[int, dict] = {}
            for inst in completed_rows:
                engineer = db.get(User, inst.assigned_engineer) if inst.assigned_engineer else None
                if engineer is None or not engineer.email:
                    continue
                group = payee_groups.setdefault(engineer.id, {
                    "email": engineer.email,
                    "name": engineer.name,
                    "items": [],
                    "total": 0.0,
                    "payment_type": inst.payment_type_paid or inst.payment_type_requested,
                    "payment_reference": inst.payment_reference,
                    "payment_paid_on": inst.payment_paid_on,
                })
                amount = float(inst.payment_amount_paid or inst.payment_amount_requested or 0)
                group["items"].append(("Installation", f"#{inst.id}", amount))
                group["total"] += amount

            for group in payee_groups.values():
                if len(group["items"]) == 1:
                    label, amount = group["items"][0][1], group["items"][0][2]
                    notify_payment_credited(
                        background_tasks,
                        payee_email=group["email"],
                        payee_name=group["name"],
                        module="installation",
                        label=label,
                        amount=amount,
                        payment_type=group["payment_type"],
                        payment_reference=group["payment_reference"],
                        payment_paid_on=group["payment_paid_on"],
                    )
                else:
                    notify_pooled_payment_credited(
                        background_tasks,
                        payee_email=group["email"],
                        payee_name=group["name"],
                        items=group["items"],
                        total_amount=group["total"],
                        payment_type=group["payment_type"],
                        payment_reference=group["payment_reference"],
                        payment_paid_on=group["payment_paid_on"],
                    )

    for inst in rows:
        _sync_order_completion_state(db, inst)

    db.commit()
    for inst in rows:
        db.refresh(inst)
    return [InstallationOut(**_hydrate(db, inst, viewer=user)) for inst in rows]


@router.delete("/{installation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_installation(
    installation_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    inst = _load_visible(db, user, installation_id)
    if not can_act_on(db, user, "installations", "can_delete", None):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Your role cannot delete this installation request")
    db.delete(inst)
    db.commit()


@router.post("/{installation_id}/reject", response_model=InstallationOut)
def reject_installation_request(
    installation_id: int,
    background_tasks: BackgroundTasks,
    body: dict,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    from app.services import service_closure

    inst = _load_visible(db, user, installation_id)
    if canonical_role_key(user.role) not in {"admin", "service_manager"}:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin or Service Manager can reject an installation request")
    if inst.rejected_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This installation request is already rejected")
    if inst.status in service_closure.INSTALL_NOT_REJECTABLE:
        raise HTTPException(status.HTTP_409_CONFLICT, f"A request in '{inst.status}' cannot be rejected")
    code = str(body.get("reason") or "")
    reason = service_closure.REJECT_REASONS.get(code)
    if reason is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Choose a reason")
    remarks = str(body.get("remarks") or "").strip()
    if len(remarks) < 10:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Write remarks of at least 10 characters")
    label, customer_text = reason
    if code == "other":
        customer_text = str(body.get("customer_text") or "").strip()
        if len(customer_text) < 10:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Write the sentence the customer will read")
    old_status = service_closure.mark_installation_rejected(db, inst)
    log_installation_action(db, inst, action="Rejected", user=user, old_status=old_status, new_status=inst.status,
                            remarks=f"{label}: {remarks}", metadata={"reason": code, "customer_text": customer_text})
    email = (inst.customer_email or "").strip()
    if email:
        complaint = db.get(Complaint, inst.complaint_id) if inst.complaint_id else None
        raised = inst.created_at.strftime("%d/%m/%Y") if inst.created_at else "-"
        background_tasks.add_task(service_closure.send_rejection_mail, email, inst.customer_name, f"INST-{inst.id}",
                                  complaint.comp_no if complaint else None, raised, customer_text, "installation")
    log_installation_action(db, inst, action="Rejection mail queued for customer" if email else "No customer email: rejection mail not sent",
                            user=user, remarks=email or None)
    db.commit()
    db.refresh(inst)
    return InstallationOut(**_hydrate(db, inst, viewer=user))


@router.get("/{installation_id}/audit")
def installation_audit(installation_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Everything that ever happened to this installation request and its complaint, newest first."""
    from app.models.complaint import ComplaintStatusLog
    from app.models.installation import InstallationStatusLog

    inst = _load_visible(db, user, installation_id)

    def name(user_id):
        row = db.get(User, user_id) if user_id else None
        return row.name if row else None

    complaint = db.get(Complaint, inst.complaint_id) if inst.complaint_id else None
    ref = f"INST-{inst.id}"
    entries = [{"source": "Installation", "ref": ref, "action": row.action, "old_status": row.old_status, "new_status": row.new_status,
                "by": name(row.performed_by) or row.performed_role or "System", "role": row.performed_role, "remarks": row.remarks, "at": row.created_at}
               for row in db.scalars(select(InstallationStatusLog).where(InstallationStatusLog.installation_request_id == inst.id))]
    if complaint is not None:
        entries += [{"source": "Complaint", "ref": complaint.comp_no, "action": row.action_taken or "Updated", "old_status": row.old_status,
                     "new_status": row.new_status, "by": name(row.changed_by) or "System", "role": None, "remarks": row.remark, "at": row.changed_at}
                    for row in db.scalars(select(ComplaintStatusLog).where(ComplaintStatusLog.complaint_id == complaint.id))]
    entries.sort(key=lambda e: e["at"].isoformat()[:19] if e["at"] else "", reverse=True)
    earlier = []
    mobile = (inst.contact_number or "").strip()
    if mobile:
        earlier = [{"id": row.id, "request_no": f"INST-{row.id}", "rejected_at": row.rejected_at}
                   for row in db.scalars(select(InstallationRequest).where(
                       InstallationRequest.contact_number == mobile, InstallationRequest.rejected_at.is_not(None), InstallationRequest.id < inst.id
                   ).order_by(InstallationRequest.id.desc()).limit(10))]
    return {"request_no": ref, "complaint_no": complaint.comp_no if complaint else None, "customer_name": inst.customer_name,
            "status": inst.status, "entries": entries, "earlier_rejected": earlier}
