from sqlalchemy import ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models._mixins import TimestampMixin


class UserFeatureDismissal(Base, TimestampMixin):
    """A person pressed 'Got it' on the NEW note of a feature."""

    __tablename__ = "user_feature_dismissals"
    __table_args__ = (UniqueConstraint("user_id", "feature", name="uq_user_feature_dismissal"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    feature: Mapped[str] = mapped_column(String(60), nullable=False)
