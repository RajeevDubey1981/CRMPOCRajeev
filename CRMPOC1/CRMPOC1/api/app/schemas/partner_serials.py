from datetime import datetime, timezone
from enum import Enum
from typing import Annotated

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StringConstraints, WithJsonSchema, field_validator


class PartnerAbility(str, Enum):
    SERIAL_VALIDATE = "serial:validate"
    SERIAL_ORDER = "serial:validate-by-order"
    SERIAL_BULK = "serial:validate-bulk"
    OEM_VALIDATE = "oem:validate"
    OEM_BLOCK = "oem:block"
    OEM_UNBLOCK = "oem:unblock"


Code = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=100)]
DealerCode = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=50)]
OrderNumber = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=255)]
RecordId = Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)]


class SerialInput(BaseModel):
    material_code: Code = Field(validation_alias=AliasChoices("materialCode", "MaterialCode", "material_code"))
    serial_number: Code = Field(
        validation_alias=AliasChoices("serialNumber", "serialNo", "SerialNo", "SerialNumber", "serial_number", "serial_no"),
    )
    dealer_code: DealerCode = Field(validation_alias=AliasChoices("dealerCode", "DealerCode", "dealer_code"))


class OemSerialInput(SerialInput):
    material_code: Code = Field(validation_alias=AliasChoices("MaterialCode", "materialCode", "material_code"))
    serial_number: Annotated[
        str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=15)
    ] = Field(validation_alias=AliasChoices("SerialNo", "serialNo", "serialNumber", "serial_no"))
    dealer_code: DealerCode = Field(validation_alias=AliasChoices("DealerCode", "dealerCode", "dealer_code"))


class OrderReference(BaseModel):
    order_id: RecordId | OrderNumber = Field(validation_alias=AliasChoices("orderId", "order_id"))


class OrderInput(OrderReference):
    item_id: RecordId | None = Field(None, validation_alias=AliasChoices("itemId", "item_id"))


class BulkItemInput(BaseModel):
    item_id: RecordId = Field(validation_alias=AliasChoices("itemId", "item_id"))


class BulkOrderInput(OrderReference):
    # Keep the item schema inline because Swagger embeds this request schema.
    items: list[Annotated[BulkItemInput, WithJsonSchema(BulkItemInput.model_json_schema())]] = Field(min_length=1)


class IntegrationCreate(BaseModel):
    name: Code
    vendor_ids: set[RecordId] = Field(min_length=1)


class IntegrationOut(BaseModel):
    id: int
    name: str
    is_active: bool
    vendor_ids: list[int]


class TokenCreate(BaseModel):
    abilities: set[PartnerAbility] = Field(min_length=1)
    expires_in_hours: int = Field(default=720, strict=True, ge=1, le=2160)


class TokenOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    abilities: list[PartnerAbility]
    expires_at: datetime
    revoked_at: datetime | None

    @field_validator("expires_at", "revoked_at")
    @classmethod
    def utc_timestamp(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class IssuedToken(TokenOut):
    token: str
    token_type: str = "Bearer"


class OemDealerCodeInput(BaseModel):
    code: DealerCode
