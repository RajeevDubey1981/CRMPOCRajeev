from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models._mixins import TimestampMixin, SoftDeleteMixin


class User(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(100), nullable=False, default="callcenter")
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    pincode: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)  # where an engineer works
    state: Mapped[str | None] = mapped_column(String(100), nullable=True)
    district: Mapped[str | None] = mapped_column(String(100), nullable=True)
    extra_pincodes: Mapped[str | None] = mapped_column(Text, nullable=True)  # other pin codes an engineer covers, comma separated
    coverage: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON, see app/services/coverage.py
    vendor_types: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON list: GeM, CSD, Retail, SSD ... a vendor can be several at once
    skills: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON list of item categories the engineer works on; empty = any
    login_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")  # successful logins, for the NEW feature mark
    can_manage_bids: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    can_manage_marketing: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    # How many days this engineer is paid within, of each amount credited to them. Null = no cycle set.
    payment_cycle_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    id_proof_blob: Mapped[bytes | None] = mapped_column(LargeBinary().with_variant(LargeBinary(length=(2**32) - 1), "mysql"), nullable=True)
    id_proof_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    id_proof_content_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    id_proof_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    profile_picture_blob: Mapped[bytes | None] = mapped_column(LargeBinary().with_variant(LargeBinary(length=(2**32) - 1), "mysql"), nullable=True)
    profile_picture_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    profile_picture_content_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    profile_picture_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Bank account to pay this engineer (GST or Non-GST -- both are just a role string, not a separate
    # field). Never serialized on the general UserOut; see GET /api/users/{id}/bank-details and the
    # ledger's own can_edit-gated detail endpoint for the only two places these are read back out.
    bank_account_holder_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    bank_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    bank_account_number: Mapped[str | None] = mapped_column(String(40), nullable=True)
    bank_ifsc: Mapped[str | None] = mapped_column(String(20), nullable=True)
    bank_branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Login lockout: counts consecutive wrong passwords, reset to 0 on a successful login. Once it hits
    # the threshold (see routers/auth.py) locked_until is set and login is refused until that time passes.
    # Naive UTC on purpose, not DateTime(timezone=True): MySQL has no concept of a stored UTC offset, so
    # a round-tripped "timezone-aware" column comes back naive anyway -- comparing it against an aware
    # datetime.now(timezone.utc) in Python raises TypeError. Store and compare naive UTC throughout.
    failed_login_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=False), nullable=True)
