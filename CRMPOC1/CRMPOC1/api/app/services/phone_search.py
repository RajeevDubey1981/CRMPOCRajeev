"""Searching a stored mobile number the way people type it: with spaces, dashes, +91 or a leading 0."""
from __future__ import annotations

import re

from sqlalchemy import func


def mobile_digits(text: str | None) -> str:
    digits = re.sub(r"\D", "", text or "")
    if len(digits) > 10 and digits.startswith("91"):
        digits = digits[2:]
    return digits.lstrip("0") if len(digits) > 10 else digits


def mobile_matches(column, text: str | None):
    """True where the stored number (often two numbers in one field, with spaces or dashes) contains what was typed."""
    digits = mobile_digits(text)
    if not digits:
        return None
    clean = func.replace(func.replace(func.replace(func.replace(column, " ", ""), "-", ""), "+", ""), ".", "")
    return clean.ilike(f"%{digits}%")
