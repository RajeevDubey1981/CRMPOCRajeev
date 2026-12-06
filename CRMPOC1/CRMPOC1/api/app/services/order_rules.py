"""What an order must have before it moves on, the same for Admin, the team and vendors.

- every order has a customer mobile number;
- Shipped needs the OEM bill (number, line, amount, qty on the line), the courier and the freight amount;
- In Transit and Delivered also need the LRN No;
- a vendor sees In Transit only once the order is Shipped, and Delivered only once it is In Transit.
"""

from __future__ import annotations

import re

SHIPPED_STATUSES = ("Shipped", "In Transit", "Delivered")
LRN_STATUSES = ("In Transit", "Delivered")
# the status list a vendor is offered, by where the order is now
VENDOR_NEXT = {"Shipped": ("Shipped", "In Transit"), "In Transit": ("In Transit", "Delivered")}


def _mobile_digits(text: str) -> str:
    digits = re.sub(r"\D", "", text or "")
    if len(digits) > 10 and digits.startswith("91"):
        digits = digits[2:]
    return digits.lstrip("0") if len(digits) > 10 else digits


def contact_error(contact: str | None) -> str | None:
    """None when the contact holds at least one valid 10 digit mobile number (two numbers may be given)."""
    text = (contact or "").strip()
    if not text:
        return "Customer contact mobile number is required"
    if not any(re.fullmatch(r"[6-9]\d{9}", _mobile_digits(part)) for part in re.split(r"[,;/]", text)):
        return "Enter a valid 10 digit mobile number for the customer contact"
    return None


def _blank(value) -> bool:
    return value is None or str(value).strip() == ""


def shipping_errors(order) -> list[str]:
    """Everything still missing for the order's current status."""
    errors: list[str] = []
    status = (order.status or "").strip()
    if status in SHIPPED_STATUSES:
        if _blank(order.oem_bill_no):
            errors.append("OEM Bill No is required")
        if _blank(order.oem_bill_line_no):
            errors.append("Bill Line No is required")
        if order.oem_bill_amount is None or float(order.oem_bill_amount) <= 0:
            errors.append("Bill Amount is required")
        if order.oem_bill_qty is None or int(order.oem_bill_qty) <= 0:
            errors.append("Qty on the bill line is required")
        if order.courier_id is None:
            errors.append("Courier is required")
        if order.freight_amount is None or float(order.freight_amount) < 0:
            errors.append("Freight Amount is required (0 if there is none)")
    if status in LRN_STATUSES and _blank(order.lrn_no):
        errors.append(f"LRN No is required for {status}")
    return errors


def vendor_transition_error(old_status: str | None, new_status: str | None) -> str | None:
    old, new = (old_status or "").strip(), (new_status or "").strip()
    if not new or new == old:
        return None
    allowed = VENDOR_NEXT.get(old)
    if allowed is None or new not in allowed:
        if old in ("Pending", ""):
            return "The status can be changed only after Admin or the team has Shipped the order"
        return f"A vendor cannot move an order from {old} to {new}"
    return None


def order_rule_errors(order) -> list[str]:
    errors: list[str] = []
    error = contact_error(order.customer_contact)
    if error:
        errors.append(error)
    errors += shipping_errors(order)
    return errors
