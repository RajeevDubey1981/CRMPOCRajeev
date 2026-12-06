// The same rules the server checks when an order is saved (api/app/services/order_rules.py), so people are told
// before they press Save. The server stays the judge.
export const SHIPPED_STATUSES = ["Shipped", "In Transit", "Delivered"];
export const LRN_STATUSES = ["In Transit", "Delivered"];
// the status list a vendor is offered, by where the order is now
export const VENDOR_NEXT = { Shipped: ["Shipped", "In Transit"], "In Transit": ["In Transit", "Delivered"] };

function mobileDigits(text) {
  let digits = String(text || "").replace(/\D/g, "");
  if (digits.length > 10 && digits.startsWith("91")) digits = digits.slice(2);
  return digits.length > 10 ? digits.replace(/^0+/, "") : digits;
}

export function contactError(contact) {
  const text = String(contact || "").trim();
  if (!text) return "Customer contact mobile number is required";
  if (!text.split(/[,;/]/).some((part) => /^[6-9]\d{9}$/.test(mobileDigits(part)))) return "Enter a valid 10 digit mobile number for the customer contact";
  return null;
}

const blank = (v) => v === null || v === undefined || String(v).trim() === "";
const positive = (v) => !blank(v) && Number(v) > 0;

// v: the values the order will have after saving
export function shippingProblems(status, v) {
  const out = [];
  if (SHIPPED_STATUSES.includes(status)) {
    if (blank(v.oem_bill_no)) out.push("OEM Bill No is required");
    if (blank(v.oem_bill_line_no)) out.push("Bill Line No is required");
    if (!positive(v.oem_bill_amount)) out.push("Bill Amount is required");
    if (!positive(v.oem_bill_qty)) out.push("Qty on the bill line is required");
    if (blank(v.courier_id)) out.push("Courier is required");
    if (blank(v.freight_amount) || Number(v.freight_amount) < 0) out.push("Freight Amount is required (0 if there is none)");
  }
  if (LRN_STATUSES.includes(status) && blank(v.lrn_no)) out.push(`LRN No is required for ${status}`);
  return out;
}
