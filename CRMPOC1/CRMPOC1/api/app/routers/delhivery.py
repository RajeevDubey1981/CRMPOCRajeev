"""Delhivery B2B look-ups for office staff: is a pincode serviceable, and where is an LR."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, status

from app.deps import get_current_user
from app.models.user import User
from app.services import delhivery_b2b
from app.services.role_access import role_key

router = APIRouter(prefix="/api/delhivery", tags=["delhivery"])

ALLOWED_ROLES = {"admin", "sub_admin", "accounts"}


def _staff(user: User = Depends(get_current_user)) -> User:
    if role_key(user.role) not in ALLOWED_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only Admin, Sub Admin and Accounts can use Delhivery")
    return user


def _call(function, value: str):
    try:
        return {"environment": delhivery_b2b.environment(), "data": function(value)}
    except delhivery_b2b.DelhiveryError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc


@router.get("/status")
def delhivery_status(_: User = Depends(_staff)):
    return {"configured": delhivery_b2b.configured(), "environment": delhivery_b2b.environment()}


@router.get("/pincode/{pincode}")
def check_pincode(pincode: str, _: User = Depends(_staff)):
    if not re.fullmatch(r"\d{6}", pincode):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Enter a 6-digit pincode")
    return _call(delhivery_b2b.pincode_serviceability, pincode)


@router.get("/track/{lr_number}")
def track(lr_number: str, _: User = Depends(_staff)):
    if not re.fullmatch(r"[A-Za-z0-9]{5,30}", lr_number):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Enter a valid LR number")
    return _call(delhivery_b2b.track_lr, lr_number)
