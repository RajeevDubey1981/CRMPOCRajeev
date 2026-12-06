"""One-off: make every vendor's OEM bill a Debit (Lena hai) and every OEM-bill return a Credit, and post any bill missing from the ledger.

Run on the server inside the API folder:   python fix_oem_bill_debit.py [--apply]
Without --apply it only prints what it would change."""
import sys
from sqlalchemy import select

from app.database import SessionLocal
from app.models.account_ledger import AccountLedgerEntry
from app.models.order import Order

apply = "--apply" in sys.argv
db = SessionLocal()
flipped = posted = fixed_amt = returns = 0
for o in db.scalars(select(Order).where(Order.deleted_at.is_(None), Order.vendor_id.is_not(None), Order.oem_bill_amount.is_not(None))):
    e = db.scalar(select(AccountLedgerEntry).where(AccountLedgerEntry.party_type == "vendor", AccountLedgerEntry.source_type == "oem_bill", AccountLedgerEntry.source_id == o.id))
    desc = f"OEM Bill {o.oem_bill_no or '—'} — Order {o.order_no or o.id}"
    if e is None:
        posted += 1
        print("POST   order", o.id, o.order_no, "vendor", o.vendor_id, float(o.oem_bill_amount))
        if apply:
            db.add(AccountLedgerEntry(party_type="vendor", party_id=o.vendor_id, entry_type="debit", amount=o.oem_bill_amount, description=desc, source_type="oem_bill", source_id=o.id, entry_date=o.order_date, created_by_user_id=o.created_by))
        continue
    if e.entry_type != "debit":
        flipped += 1
        print("FLIP   order", o.id, o.order_no, "vendor", e.party_id, float(e.amount))
        if apply:
            e.entry_type = "debit"
    if float(e.amount) != float(o.oem_bill_amount) or e.party_id != o.vendor_id:
        fixed_amt += 1
        print("AMOUNT order", o.id, float(e.amount), "->", float(o.oem_bill_amount), "vendor", e.party_id, "->", o.vendor_id)
        if apply:
            e.amount = o.oem_bill_amount
            e.party_id = o.vendor_id
for e in db.scalars(select(AccountLedgerEntry).where(AccountLedgerEntry.party_type == "vendor", AccountLedgerEntry.source_type == "return", AccountLedgerEntry.entry_type == "debit")):
    returns += 1
    print("RETURN flip entry", e.id, "order", e.source_id, float(e.amount))
    if apply:
        e.entry_type = "credit"
# orphan bills (order bill removed/vendor cleared) are left alone and only reported
if apply:
    db.commit()
print(f"\n{'APPLIED' if apply else 'DRY RUN'}: posted {posted}, bill flipped to Debit {flipped}, amount/vendor corrected {fixed_amt}, returns flipped to Credit {returns}")
