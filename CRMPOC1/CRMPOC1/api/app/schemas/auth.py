from pydantic import BaseModel, EmailStr, Field, computed_field


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: "UserOut"

    @computed_field
    @property
    def token(self) -> str:
        return self.access_token


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class UserPermissionOut(BaseModel):
    module: str
    sub_module: str | None = None
    can_view: bool = False
    can_create: bool = False
    can_edit: bool = False
    can_delete: bool = False
    can_export: bool = False


class UserOut(BaseModel):
    id: int
    name: str
    email: EmailStr
    role: str
    phone: str | None = None
    is_active: bool
    can_manage_bids: bool = False
    can_manage_marketing: bool = False
    vendor_types: list[str] = Field(default_factory=list)  # GeM, CSD, Retail, SSD -- what this vendor login works as
    permissions: list[UserPermissionOut] = Field(default_factory=list)

    class Config:
        from_attributes = True


TokenResponse.model_rebuild()
