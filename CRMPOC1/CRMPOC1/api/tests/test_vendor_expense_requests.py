from __future__ import annotations

import io
import os
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

os.environ.setdefault("MYSQL_DATABASE_URL", "sqlite://")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models import User
from app.models.account_ledger import AccountLedgerEntry
from app.models.order import Order
from app.models.vendor import Vendor
from app.routers import vendor_expense_requests as ver
from app.security import create_access_token, hash_password
from app.seed import seed_roles


class VendorExpenseRequestTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
        db = self.Session()
        seed_roles(db)
        from app.models.role import Permission, Role
        admin_role = db.scalar(select(Role).where(Role.name == "admin"))
        db.add(Permission(role_id=admin_role.id, module="vendor_ledger", can_view=True))
        db.flush()
        self.tokens = {}
        for role in ("vendor", "sub_admin", "accounts", "audit", "admin", "engineer"):
            u = User(name=role, email=f"{role}@t.com", password_hash=hash_password("pw123456"), role=role, is_active=True)
            db.add(u)
            db.flush()
            self.tokens[role] = create_access_token(subject=str(u.id), extra_claims={"role": role})
        vendor = Vendor(vendor_code="V1", name_of_firm="Own Vendor", email="vendor@t.com")
        other = Vendor(vendor_code="V2", name_of_firm="Other Vendor", email="other@t.com")
        db.add_all([vendor, other])
        db.flush()
        mine = Order(order_no="GEMC-MINE", order_date=date(2026, 12, 1), vendor_id=vendor.id, customer_contact="9000000001")
        theirs = Order(order_no="GEMC-THEIRS", order_date=date(2026, 12, 1), vendor_id=other.id, customer_contact="9000000002")
        db.add_all([mine, theirs])
        db.commit()
        self.vendor_id, self.mine, self.theirs = vendor.id, mine.id, theirs.id

        def override():
            s = self.Session()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = override
        self.client = TestClient(app, raise_server_exceptions=False)
        patcher = mock.patch.object(ver, "save_upload", mock.AsyncMock(return_value="/uploads/vendor_expenses/proof.png"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        app.dependency_overrides.clear()

    def h(self, role):
        return {"Authorization": f"Bearer {self.tokens[role]}"}

    def raise_one(self, order_id=None, **over):
        data = {"order_id": order_id or self.mine, "kind": "Freight / transport", "amount": "4500", "reason": "Extra truck for the last mile", **over}
        return self.client.post("/api/vendor-expense-requests", data=data, files={"proof": ("bill.png", io.BytesIO(b"x"), "image/png")}, headers=self.h("vendor"))

    def act(self, role, rid, what, note=None):
        return self.client.post(f"/api/vendor-expense-requests/{rid}/{what}", json={"note": note}, headers=self.h(role))

    def test_the_three_approvers_in_order_then_the_ledger(self):
        r = self.raise_one()
        self.assertEqual(r.status_code, 200, r.text)
        rid = r.json()["id"]
        self.assertEqual((r.json()["status"], r.json()["stage_label"]), ("Pending", "Sub Admin"))
        self.assertEqual(self.act("admin", rid, "approve").status_code, 409, "the Admin cannot jump the line")
        self.assertEqual(self.act("accounts", rid, "approve").status_code, 409)
        self.assertEqual(self.act("audit", rid, "approve").status_code, 404, "Audit no longer approves these")
        for role in ("sub_admin", "accounts"):
            ok = self.act(role, rid, "approve")
            self.assertEqual(ok.status_code, 200, (role, ok.text))
            with self.Session() as s:
                self.assertEqual(s.scalar(select(AccountLedgerEntry).where(AccountLedgerEntry.source_type == "vendor_expense_request")), None, "nothing is posted before the Admin")
        done = self.act("admin", rid, "approve")
        self.assertEqual((done.status_code, done.json()["status"]), (200, "Posted"), done.text)
        with self.Session() as s:
            entry = s.scalar(select(AccountLedgerEntry).where(AccountLedgerEntry.source_type == "vendor_expense_request"))
            self.assertEqual((entry.party_type, entry.party_id, entry.entry_type, float(entry.amount)), ("vendor", self.vendor_id, "credit", 4500.0))
        self.assertEqual(self.act("admin", rid, "approve").status_code, 409, "cannot post twice")

    def test_a_rejection_needs_a_reason_and_closes_the_request(self):
        rid = self.raise_one().json()["id"]
        self.assertEqual(self.act("sub_admin", rid, "reject", "no").status_code, 400)
        rejected = self.act("sub_admin", rid, "reject", "The bill is not readable")
        self.assertEqual((rejected.status_code, rejected.json()["status"]), (200, "Rejected"), rejected.text)
        self.assertEqual(self.act("accounts", rid, "approve").status_code, 409)
        with self.Session() as s:
            self.assertIsNone(s.scalar(select(AccountLedgerEntry).where(AccountLedgerEntry.source_type == "vendor_expense_request")))

    def test_only_own_orders_and_only_a_vendor_can_raise(self):
        self.assertEqual(self.raise_one(order_id=self.theirs).status_code, 404, "another vendor's order")
        self.assertEqual(self.raise_one(amount="0").status_code, 400)
        self.assertEqual(self.raise_one(reason="x").status_code, 400)
        other = self.client.post("/api/vendor-expense-requests", data={"order_id": self.mine, "kind": "Other", "amount": "10", "reason": "valid reason"},
                                 files={"proof": ("b.png", io.BytesIO(b"x"), "image/png")}, headers=self.h("sub_admin"))
        self.assertEqual(other.status_code, 403)
        self.assertEqual(self.client.get("/api/vendor-expense-requests", headers=self.h("engineer")).status_code, 403)

    def test_queues_follow_the_stage(self):
        rid = self.raise_one().json()["id"]
        mine = self.client.get("/api/vendor-expense-requests", params={"queue": "true"}, headers=self.h("sub_admin")).json()
        self.assertEqual((len(mine["items"]), mine["waiting_for_me"]), (1, 1))
        later = self.client.get("/api/vendor-expense-requests", params={"queue": "true"}, headers=self.h("accounts")).json()
        self.assertEqual(len(later["items"]), 0)
        self.act("sub_admin", rid, "approve")
        self.assertEqual(len(self.client.get("/api/vendor-expense-requests", params={"queue": "true"}, headers=self.h("accounts")).json()["items"]), 1)
        own = self.client.get("/api/vendor-expense-requests", headers=self.h("vendor")).json()
        self.assertEqual(own["items"][0]["where"], "With Accounts")



    # ---- extra delivery / other expense raised from the INDcool side ----
    def raise_extra(self, role="admin", **kw):
        body = {"order_id": self.mine, "amount": 7000, "reason": "Extra delivery by tempo"}
        body.update(kw)
        return self.client.post("/api/ledger/vendor-expenses", json=body, headers=self.h(role))

    def test_extra_expense_reaches_the_vendor_only_after_sub_admin_or_admin_approves(self):
        r = self.raise_extra()
        self.assertEqual(r.status_code, 200, r.text)
        eid = r.json()["id"]
        self.assertEqual(r.json()["status"], "Awaiting Approval")
        mine = self.client.get("/api/ledger/vendor-expenses", headers=self.h("vendor")).json()
        self.assertEqual(mine, [], "the vendor sees nothing yet")
        self.assertEqual(self.client.post(f"/api/ledger/vendor-expenses/{eid}/decide", json={"decision": "Approved"}, headers=self.h("vendor")).status_code, 400)
        self.assertEqual(self.client.post(f"/api/ledger/vendor-expenses/{eid}/review", json={"decision": "Approved"}, headers=self.h("accounts")).status_code, 403)
        ok = self.client.post(f"/api/ledger/vendor-expenses/{eid}/review", json={"decision": "Approved"}, headers=self.h("sub_admin"))
        self.assertEqual((ok.status_code, ok.json()["status"]), (200, "Pending"), ok.text)
        self.assertEqual(len(self.client.get("/api/ledger/vendor-expenses", headers=self.h("vendor")).json()), 1)

    def test_rejected_extra_expense_stays_away_from_the_vendor_and_can_be_raised_again(self):
        eid = self.raise_extra().json()["id"]
        self.assertEqual(self.client.post(f"/api/ledger/vendor-expenses/{eid}/review", json={"decision": "Rejected", "note": "no"}, headers=self.h("admin")).status_code, 400)
        rej = self.client.post(f"/api/ledger/vendor-expenses/{eid}/review", json={"decision": "Rejected", "note": "Bill is not attached"}, headers=self.h("admin"))
        self.assertEqual((rej.status_code, rej.json()["status"]), (200, "Rejected"), rej.text)
        self.assertEqual(self.client.get("/api/ledger/vendor-expenses", headers=self.h("vendor")).json(), [])
        bad = self.client.post(f"/api/ledger/vendor-expenses/{eid}/reraise", json={"amend": True, "amount": 6000, "reason": "x"}, headers=self.h("admin"))
        self.assertEqual(bad.status_code, 400)
        again = self.client.post(f"/api/ledger/vendor-expenses/{eid}/reraise", json={"amend": True, "amount": 6000, "reason": "Amount lowered, bill attached"}, headers=self.h("admin"))
        self.assertEqual(again.status_code, 200, again.text)
        self.assertEqual((again.json()["status"], again.json()["amount"], again.json()["reraised_from_id"]), ("Awaiting Approval", 6000.0, eid))
        self.assertEqual(self.client.post(f"/api/ledger/vendor-expenses/{eid}/reraise", json={}, headers=self.h("admin")).status_code, 409, "only once")
        # the list totals count the old one as re-raised, not rejected
        resp = self.client.get("/api/ledger/vendors", headers=self.h("admin")); self.assertEqual(resp.status_code, 200, resp.text); rows = resp.json()
        ex = [r for r in rows if r["id"] == self.vendor_id][0]["expenses"]["extra"]
        self.assertEqual((ex["reraised_count"], ex["rejected_count"], ex["awaiting_count"]), (1, 0, 1))


if __name__ == "__main__":
    unittest.main()
