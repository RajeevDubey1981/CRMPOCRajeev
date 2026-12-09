from datetime import date, datetime
from pydantic import BaseModel, Field

from app.schemas.place import PlaceIn
from app.schemas.order import OrderConsigneeAddressOut


class InstallationCreate(PlaceIn):
    customer_name: str
    contact_number: str
    customer_email: str | None = None
    address: str | None = None
    order_item_id: int | None = None
    order_id: int | None = None
    product_name: str | None = None
    request_date: datetime | None = None
    source: str | None = None


class InstallationStatusUpdate(PlaceIn):
    customer_name: str | None = None
    contact_number: str | None = None
    address: str | None = None
    product_name: str | None = None
    installation_date: datetime | None = None
    work_report: str | None = None
    status: str | None = None


class InstallationServiceUserAssignIn(BaseModel):
    service_user_id: int
    remarks: str | None = None


class InstallationServiceUserReturnIn(BaseModel):
    remarks: str | None = None


class AdminInstallationPaymentUpdate(BaseModel):
    payment_amount_requested: float | None = None
    payment_amount_paid: float | None = None
    payment_type_requested: str | None = None
    payment_type_paid: str | None = None


class InstallationBulkUpdateRequest(BaseModel):
    installation_ids: list[int]
    new_status: str
    installation_date: datetime | None = None
    work_report: str | None = None
    payment_amount: float | None = None
    payment_type: str | None = None


class InstallationListItem(BaseModel):
    id: int
    source: str = "vendor"
    order_item_id: int | None = None
    item_code: str | None = None
    customer_name: str
    contact_number: str
    product_name: str | None
    order_no: str | None = None
    vendor_name: str | None = None
    serial_no: str | None = None
    serial_no_2: str | None = None
    status: str
    request_date: datetime
    installation_date: datetime | None
    assigned_engineer: int | None = None
    assigned_engineer_name: str | None
    assigned_service_user_id: int | None = None
    assigned_service_user_name: str | None = None
    needs_service_team: bool = False
    settlement_approved_by_name: str | None
    admin_approval_remark: str | None = None
    payment_amount_requested: float | None = None
    payment_type_requested: str | None = None
    payment_qr_code_path: str | None = None
    payment_qr_code_filename: str | None = None
    payment_proof_file_path: str | None = None
    complaint_id: int | None = None
    complaint_no: str | None = None
    group_pending_count: int | None = None
    group_completed_count: int | None = None
    group_stage_counts: dict[str, int] | None = None  # how many requests of this item code and order are in each stage


class InstallationListResponse(BaseModel):
    items: list[InstallationListItem]
    total: int
    page: int
    per_page: int
    stage_counts: dict[str, int] = {}  # per stage, for the filters in force except the stage itself
    # Serial already verified by the engineer, but nobody on the Service Team has been assigned yet --
    # the one gap the "Needs Service Team" chip exists to close. Not a stage (it's about
    # assigned_service_user_id, not status), so it doesn't fit stage_counts.
    needs_service_team_count: int = 0


class InstallationPaymentHistoryItem(BaseModel):
    id: int
    order_no: str | None = None
    item_code: str | None = None
    customer_name: str
    assigned_engineer_name: str | None = None
    payment_amount_requested: float | None = None
    payment_amount_paid: float | None = None
    payment_type_requested: str | None = None
    payment_type_paid: str | None = None
    payment_recorded_at: datetime | None = None
    payment_recorded_by_name: str | None = None
    installation_date: datetime | None = None
    status: str


class InstallationPaymentHistoryRequestItem(BaseModel):
    id: int
    source_type: str = "installation"
    order_no: str | None = None
    item_code: str | None = None
    customer_name: str
    installation_date: datetime | None = None
    requested_amount: float | None = None
    paid_amount: float | None = None
    status: str
    payment_proof_file_path: str | None = None


class InstallationPaymentHistoryGroupItem(BaseModel):
    id: int
    payment_type: str
    total_amount: float
    request_count: int
    recorded_at: datetime
    recorded_by_name: str | None = None
    engineer_name: str | None = None
    requests: list[InstallationPaymentHistoryRequestItem]


class InstallationPaymentHistoryResponse(BaseModel):
    items: list[InstallationPaymentHistoryGroupItem]
    total: int
    page: int
    per_page: int


class InstallationEngineerAssignmentOption(BaseModel):
    id: int
    name: str
    email: str
    pending_requests: int = 0
    rating: float = 0.0
    completed_requests: int = 0
    pincode: str | None = None
    state: str | None = None
    district: str | None = None
    extra_pincodes: list[str] = []
    coverage: dict | None = None
    skills: list[str] = []
    skill_fit: int = 1  # 0 works on the category asked about, 1 no skills set or no category asked, 2 other categories only
    match: str = ""  # pincode | area | district | state | india | empty: how near the engineer is to the customer asked about


class InstallationCompletionProofOut(BaseModel):
    slot: int
    serial_no: str | None = None
    file_path: str | None = None


class PaymentApprovalLogOut(BaseModel):
    id: int
    module: str
    entity_id: int
    stage_key: str
    stage_label: str
    stage_level: int
    total_stages: int
    decision: str
    approved_by_user_id: int | None = None
    approved_by_name: str | None = None
    approver_role: str | None = None
    remarks: str | None = None
    created_at: datetime


class InstallationEngineerSerialOut(BaseModel):
    id: int
    line_no: int
    serial_no: str
    serial_no_2: str | None = None
    observation: str | None = None
    unit_status: str | None = None
    verification_status: str
    admin_remark: str | None = None
    verified_at: datetime | None = None
    submitted_at: datetime | None = None


class InstallationOut(BaseModel):
    id: int
    consignee: OrderConsigneeAddressOut | None = None
    source: str = "vendor"
    customer_name: str
    contact_number: str
    customer_email: str | None = None
    address: str | None
    pincode: str | None = None
    state: str | None = None
    district: str | None = None
    order_id: int | None = None
    order_item_id: int | None
    item_code: str | None = None
    product_name: str | None
    order_no: str | None = None
    vendor_name: str | None = None
    serial_no: str | None = None
    serial_no_2: str | None = None
    order_item_serial_no: str | None = None
    order_item_serial_no_2: str | None = None
    serial_mismatch: bool = False
    serials_on_order: bool = True
    request_date: datetime
    assigned_engineer: int | None
    assigned_engineer_name: str | None
    assigned_service_user_id: int | None = None
    assigned_service_user_name: str | None = None
    status: str
    installation_date: datetime | None
    work_report: str | None
    work_report_file_path: str | None
    work_report_file_path_2: str | None = None
    item_serial_count: int = 1
    completion_proofs: list[InstallationCompletionProofOut] = Field(default_factory=list)
    settlement_approved_by: int | None
    settlement_approved_by_name: str | None
    payment_amount_requested: float | None = None
    payment_type_requested: str | None = None
    payment_qr_code_path: str | None = None
    payment_qr_code_filename: str | None = None
    payment_proof_file_path: str | None = None
    payment_requested_at: datetime | None = None
    payment_amount_paid: float | None = None
    payment_type_paid: str | None = None
    payment_recorded_at: datetime | None = None
    payment_recorded_by: int | None = None
    payment_recorded_by_name: str | None = None
    payment_approval_status: str | None = None
    payment_approval_stage: str | None = None
    payment_approval_stage_label: str | None = None
    payment_approval_step: int | None = None
    payment_approval_total_steps: int | None = None
    payment_next_approver_role: str | None = None
    payment_approval_history: list[PaymentApprovalLogOut] = Field(default_factory=list)
    payment_reference: str | None = None
    payment_paid_on: date | None = None
    # The assigned engineer's own bank details, fetched live for Admin's final payment step --
    # only present in the response when the viewer is on a finance-adjacent stage (Accounts,
    # Audit, Admin, Sub Admin); never stored on the installation itself.
    engineer_bank_account_holder_name: str | None = None
    engineer_bank_name: str | None = None
    engineer_bank_account_number: str | None = None
    engineer_bank_ifsc: str | None = None
    complaint_id: int | None = None
    complaint_no: str | None = None
    document_upload_url: str | None = None
    document_request_sent_at: datetime | None = None
    rejected_at: datetime | None = None
    order_verified_at: datetime | None = None
    engineer_entered_serial_no: str | None = None
    engineer_entered_serial_no_2: str | None = None
    serial_verified_at: datetime | None = None
    serial_review_note: str | None = None
    admin_billing_type: str | None = None
    admin_approval_remark: str | None = None
    admin_approved_at: datetime | None = None
    engineer_site_remarks: str | None = None
    engineer_serials_submitted_at: datetime | None = None
    engineer_serials: list[InstallationEngineerSerialOut] = Field(default_factory=list)
    parent_installation_id: int | None = None
    created_at: datetime
    updated_at: datetime


class InstallationDocumentOut(BaseModel):
    id: int
    document_type: str
    file_path: str
    uploaded_by_type: str
    uploaded_by_customer_name: str | None = None
    status: str
    uploaded_at: datetime
    review_remarks: str | None = None


class InstallationHistoryEntry(BaseModel):
    id: int
    action: str
    old_status: str | None
    new_status: str | None
    performed_by_name: str | None = None
    performed_role: str | None = None
    remarks: str | None = None
    metadata_json: str | None = None
    created_at: datetime


class InstallationOrderSearchResult(BaseModel):
    order_id: int
    order_no: str | None = None
    customer_name: str | None = None
    customer_mobile: str | None = None
    customer_email: str | None = None
    customer_address: str | None = None


class InstallationVerifyOrderRequest(BaseModel):
    order_id: int


class InstallationEngineerSerialRequest(BaseModel):
    serial_no: str
    serial_no_2: str | None = None


class InstallationEngineerOrderSerialUpdate(BaseModel):
    serial_no: str
    serial_no_2: str | None = None


class InstallationEngineerSerialLine(BaseModel):
    serial_no: str
    serial_no_2: str | None = None
    observation: str | None = None
    unit_status: str | None = None


class InstallationEngineerSerialSubmitRequest(BaseModel):
    status: str | None = None
    site_remarks: str | None = None
    serials: list[InstallationEngineerSerialLine]


class InstallationEngineerSerialVerifyLine(BaseModel):
    serial_id: int
    decision: str
    admin_remark: str | None = None
    associate_serial_with_order: bool = False


class InstallationEngineerSerialFinalizeRequest(BaseModel):
    lines: list[InstallationEngineerSerialVerifyLine]
    billing_type: str | None = "Free"
    payment_amount: float | None = None
    overall_remark: str | None = None


class InstallationVerifySerialRequest(BaseModel):
    decision: str  # approve | reject | override
    serial_no: str | None = None
    serial_no_2: str | None = None
    billing_type: str | None = None  # Free | Paid
    payment_amount: float | None = None
    remark: str | None = None
    associate_serial_with_order: bool = False


class InstallationPublicDocumentContext(BaseModel):
    module: str = "installation"
    installation_request_id: int
    request_no: str
    customer_name: str
    customer_email: str | None = None
    model_details: str | None = None
    order_no: str | None = None
    serial_no: str | None = None
    serial_no_locked: bool = False
    problem_description: str | None = None
    required_documents: list[str]
    status: str


class InstallationAssignPair(BaseModel):
    installation_id: int | None = None
    order_item_id: int | None = None
    engineer_id: int


class BulkAssignRequest(BaseModel):
    assignments: list[InstallationAssignPair]


class BulkCancelRequest(BaseModel):
    installation_ids: list[int]
