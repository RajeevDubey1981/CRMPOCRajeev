from __future__ import annotations

import os
import sys
import unittest
from datetime import date
from pathlib import Path

os.environ.setdefault("MYSQL_DATABASE_URL", "sqlite://")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models import User
from app.models.item_master import ItemMaster
from app.models.order import Order, OrderItem
from app.models.service import ServiceRequest, ServiceRequestItem, ServiceRequestUnit
from app.security import create_access_token, hash_password
from app.seed import seed_roles


class UnitAssignmentReflectsTests(unittest.TestCase):
    """Picking some of the units of an order and assigning them to an engineer: the service desk's summary and the
    engineer's own screen must both show exactly the units that were picked."""

    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
        self.db = self.Session()
        seed_roles(self.db)
        self.manager = self._user("mgr@t.com", "service_manager", "Service Manager")
        self.engineer = self._user("eng@t.com", "engineer", "Engineer One")
        self.other = self._user("eng2@t.com", "engineer", "Engineer Two")
        master = ItemMaster(item_code="WAC", item_name="WAC", serial_count=1)
        self.db.add(master)
        self.db.flush()
        order = Order(order_no="GEMC-9", order_date=date(2026, 10, 1), customer_name="Bank", customer_contact="9000000000")
        self.db.add(order)
        self.db.flush()
        s = ServiceRequest(request_no="SRV_9", status="New", customer_name="Bank", customer_mobile="9000000000", order_id=order.id)
        self.db.add(s)
        self.db.flush()
        sri = ServiceRequestItem(service_request_id=s.id, order_id=order.id, item_code="WAC", item_name="WAC", ordered_quantity=3, serial_count=1)
        self.db.add(sri)
        self.db.flush()
        self.unit_ids = []
        for n in range(3):
            oi = OrderItem(order_id=order.id, item_id=master.id, item_code="WAC", serial_no=f"SER-{n}", installation_status="Completed")
            self.db.add(oi)
            self.db.flush()
            u = ServiceRequestUnit(service_request_id=s.id, service_request_item_id=sri.id, order_item_id=oi.id, serial_no=f"SER-{n}")
            self.db.add(u)
            self.db.flush()
            self.unit_ids.append(u.id)
        self.sid = s.id
        self.db.commit()

        def override():
            sess = self.Session()
            try:
                yield sess
            finally:
                sess.close()

        app.dependency_overrides[get_db] = override
        self.client = TestClient(app, raise_server_exceptions=False)

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_an_order_with_an_open_request_cannot_go_on_a_second_one(self):
        from fastapi import HTTPException

        from app.services.service_units import ensure_no_other_open_request_for_order

        order = self.db.scalar(select(Order).where(Order.order_no == "GEMC-9"))
        first = self.db.get(ServiceRequest, self.sid)
        second = ServiceRequest(request_no="SRV_10", status="New", customer_name="Bank", customer_mobile="9000000000")
        self.db.add(second)
        self.db.commit()
        with self.assertRaises(HTTPException) as ctx:
            ensure_no_other_open_request_for_order(self.db, second, order)
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIn("SRV_9", ctx.exception.detail)
        ensure_no_other_open_request_for_order(self.db, first, order)  # itself is fine
        first.status = "Closed"
        self.db.commit()
        ensure_no_other_open_request_for_order(self.db, second, order)  # once closed, a new one is allowed
        self.db.close()

    def _user(self, email, role, name):
        u = User(name=name, email=email, password_hash=hash_password("pw123456"), role=role, is_active=True)
        self.db.add(u)
        self.db.flush()
        return u

    def h(self, user):
        return {"Authorization": f"Bearer {create_access_token(subject=str(user.id), extra_claims={'role': user.role})}"}

    def test_two_of_three_units_show_as_assigned_to_both_sides(self):
        picked = self.unit_ids[:2]
        r = self.client.post(f"/api/services/{self.sid}/assign-units", json={"unit_ids": picked, "engineer_id": self.engineer.id, "billing_type": "Free"}, headers=self.h(self.manager))
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        assigned = [u for u in out["units"] if u["assigned_engineer_id"] == self.engineer.id]
        self.assertEqual(len(assigned), 2, "the answer to the assign call itself shows 2 assigned")
        self.assertEqual(sorted(u["id"] for u in assigned), sorted(picked))

        detail = self.client.get(f"/api/services/{self.sid}", headers=self.h(self.manager)).json()
        self.assertEqual(len([u for u in detail["units"] if u["assigned_engineer_id"]]), 2)

        eng_detail = self.client.get(f"/api/services/{self.sid}", headers=self.h(self.engineer))
        self.assertEqual(eng_detail.status_code, 200, eng_detail.text)
        self.assertEqual(sorted(u["id"] for u in eng_detail.json()["units"]), sorted(picked), "the engineer is sent exactly the picked units, not the unassigned third one")

        listing = self.client.get("/api/services", headers=self.h(self.engineer))
        self.assertEqual(listing.status_code, 200, listing.text)
        body = listing.json()
        rows = body["items"] if isinstance(body, dict) else body
        self.assertIn(self.sid, [row["id"] for row in rows], "the request is on the engineer's list")

        mine = self.client.get("/api/services/my-assigned-units", headers=self.h(self.engineer))
        self.assertEqual(mine.status_code, 200, mine.text)
        groups = mine.json()
        self.assertEqual(sum(len(g.get("units", [])) for g in groups), 2, mine.text)

    def test_the_third_unit_can_go_to_another_engineer(self):
        a = self.client.post(f"/api/services/{self.sid}/assign-units", json={"unit_ids": self.unit_ids[:2], "engineer_id": self.engineer.id}, headers=self.h(self.manager))
        self.assertEqual(a.status_code, 200, a.text)
        b = self.client.post(f"/api/services/{self.sid}/assign-units", json={"unit_ids": self.unit_ids[2:], "engineer_id": self.other.id}, headers=self.h(self.manager))
        self.assertEqual(b.status_code, 200, b.text)
        first = self.client.get(f"/api/services/{self.sid}", headers=self.h(self.engineer)).json()
        second = self.client.get(f"/api/services/{self.sid}", headers=self.h(self.other)).json()
        self.assertEqual(sorted(u["id"] for u in first["units"]), sorted(self.unit_ids[:2]))
        self.assertEqual([u["id"] for u in second["units"]], self.unit_ids[2:], "each engineer is sent only their own units")
        manager_view = self.client.get(f"/api/services/{self.sid}", headers=self.h(self.manager)).json()
        self.assertEqual(len(manager_view["units"]), 3, "the service desk still sees every unit")


if __name__ == "__main__":
    unittest.main()
