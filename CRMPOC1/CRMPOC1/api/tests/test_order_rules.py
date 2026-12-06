from __future__ import annotations

import os
import sys
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("MYSQL_DATABASE_URL", "sqlite://")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models import User
from app.models.courier import Courier
from app.models.order import Order
from app.security import create_access_token, hash_password
from app.seed import seed_roles
from app.services.order_rules import contact_error, shipping_errors, vendor_transition_error


class RuleFunctionTests(unittest.TestCase):
    def test_contact(self):
        self.assertIsNotNone(contact_error(""))
        self.assertIsNotNone(contact_error("12345"))
        for good in ("9831327044", "+91 98313 27044", "9831327044,9934159834", "12345, 9934159834"):
            self.assertIsNone(contact_error(good), good)

    def test_shipped_needs_the_bill_the_courier_and_the_freight_and_transit_needs_the_lrn(self):
        o = SimpleNamespace(status="Shipped", oem_bill_no=None, oem_bill_line_no=None, oem_bill_amount=None, oem_bill_qty=None, courier_id=None, freight_amount=None, lrn_no=None)
        self.assertEqual(len(shipping_errors(o)), 6)
        o.oem_bill_no, o.oem_bill_line_no, o.oem_bill_amount, o.oem_bill_qty, o.courier_id, o.freight_amount = "B/1", "1", 46339, 2, 5, 0
        self.assertEqual(shipping_errors(o), [], "freight 0 is fine, a Shipped order needs no LRN")
        o.status = "In Transit"
        self.assertEqual(shipping_errors(o), ["LRN No is required for In Transit"])
        o.lrn_no = "LR123"
        self.assertEqual(shipping_errors(o), [])
        self.assertEqual(shipping_errors(SimpleNamespace(status="Pending")), [])

    def test_the_vendor_ladder(self):
        self.assertIsNotNone(vendor_transition_error("Pending", "In Transit"))
        self.assertIsNone(vendor_transition_error("Shipped", "In Transit"))
        self.assertIsNotNone(vendor_transition_error("Shipped", "Delivered"))
        self.assertIsNone(vendor_transition_error("In Transit", "Delivered"))
        self.assertIsNone(vendor_transition_error("Shipped", "Shipped"))
        self.assertIsNotNone(vendor_transition_error("Delivered", "In Transit"))


class OrderSaveTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
        db = self.Session()
        seed_roles(db)
        admin = User(name="Admin", email="a@t.com", password_hash=hash_password("pw123456"), role="admin", is_active=True)
        db.add(admin)
        courier = Courier(courier_name="Sample Transport")
        db.add(courier)
        db.flush()
        self.courier_id = courier.id
        order = Order(order_no="GEMC-R1", order_date=date(2026, 11, 20), customer_name="Bank", customer_contact="9000000001", status="Pending")
        old = Order(order_no="GEMC-OLD", order_date=date(2026, 10, 1), customer_name="Old", customer_contact="", status="Shipped")
        db.add_all([order, old])
        db.commit()
        self.oid, self.old_id = order.id, old.id
        self.token = create_access_token(subject=str(admin.id), extra_claims={"role": "admin"})

        def override():
            s = self.Session()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_db] = override
        self.client = TestClient(app, raise_server_exceptions=False)

    def tearDown(self):
        app.dependency_overrides.clear()

    def put(self, oid, **body):
        return self.client.put(f"/api/orders/{oid}", json=body, headers={"Authorization": f"Bearer {self.token}"})

    def test_shipping_an_order_needs_everything_and_then_works(self):
        r = self.put(self.oid, status="Shipped")
        self.assertEqual(r.status_code, 400, r.text)
        for text in ("OEM Bill No", "Bill Line No", "Bill Amount", "Qty on the bill line", "Courier", "Freight Amount"):
            self.assertIn(text, r.json()["detail"])
        ok = self.put(self.oid, status="Shipped", oem_bill_no="B/9", oem_bill_line_no="1", oem_bill_amount=46339, oem_bill_qty=2, courier_id=self.courier_id, freight_amount=0)
        self.assertEqual(ok.status_code, 200, ok.text)
        transit = self.put(self.oid, status="In Transit")
        self.assertEqual(transit.status_code, 400)
        self.assertIn("LRN No", transit.json()["detail"])
        self.assertEqual(self.put(self.oid, status="In Transit", lrn_no="LR-77").status_code, 200)

    def test_oem_bill_needs_enough_advance_from_the_vendor(self):
        from app.models.account_ledger import AccountLedgerEntry
        from app.models.vendor import Vendor

        db = self.Session()
        v = Vendor(name_of_firm="Adv Vendor", vendor_code="ADV1", email="adv@v.in")
        db.add(v)
        db.flush()
        db.add(AccountLedgerEntry(party_type="vendor", party_id=v.id, entry_type="credit", amount=100000, description="Opening balance", source_type="opening_balance", entry_date=date(2026, 12, 1)))
        db.commit()
        vid = v.id
        full = dict(vendor_id=vid, status="Shipped", oem_bill_no="B/1", oem_bill_line_no="1", oem_bill_qty=2, courier_id=self.courier_id, freight_amount=0)
        short = self.put(self.oid, oem_bill_amount=150000, **full)
        self.assertEqual(short.status_code, 400, short.text)
        self.assertIn("Short by Rs. 50,000.00", short.json()["detail"])
        self.assertEqual(self.put(self.oid, oem_bill_amount=100000, **full).status_code, 200)
        # the bill is now a Debit; this order's own bill is not counted when it is changed, so lowering and re-saving work
        self.assertEqual(self.put(self.oid, oem_bill_amount=90000).status_code, 200)
        self.assertEqual(self.put(self.oid, oem_bill_amount=100001).status_code, 400)

    def test_the_mobile_number_is_a_must_when_an_order_is_saved(self):
        r = self.put(self.oid, customer_contact="")
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("mobile number is required", r.json()["detail"])
        self.assertEqual(self.put(self.oid, customer_contact="9831327044,9934159834").status_code, 200)

    def test_an_old_order_is_left_alone_until_someone_saves_it(self):
        r = self.client.get(f"/api/orders/{self.old_id}", headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(r.status_code, 200, "reading an old order is not blocked")
        self.assertEqual(self.put(self.old_id, customer_city="Jhansi").status_code, 400, "saving it asks for what is missing")


if __name__ == "__main__":
    unittest.main()
