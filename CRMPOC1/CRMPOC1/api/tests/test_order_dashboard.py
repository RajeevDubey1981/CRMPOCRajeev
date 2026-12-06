from __future__ import annotations

import os
import sys
import unittest
from datetime import date
from pathlib import Path

os.environ.setdefault("MYSQL_DATABASE_URL", "sqlite://")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models import User
from app.models.order import Order
from app.models.role import Permission, Role
from app.models.vendor import Vendor
from app.security import create_access_token, hash_password
from app.seed import seed_roles


class OrderDashboardTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
        db = self.Session()
        seed_roles(db)
        admin = User(name="Admin", email="a@t.com", password_hash=hash_password("pw123456"), role="admin", is_active=True)
        db.add(admin)
        v1, v2 = Vendor(vendor_code="V1", name_of_firm="Galaxy"), Vendor(vendor_code="V2", name_of_firm="Comtech")
        db.add_all([v1, v2])
        db.flush()
        self.v1, self.v2 = v1.id, v2.id
        base = dict(order_date=date(2026, 12, 1))
        rows = [
            Order(order_no="GEMC-1", vendor_id=v1.id, status="Pending", customer_contact="98313 27044", customer_email="a@bau.example", **base),
            Order(order_no="GEMC-2", vendor_id=v1.id, status="Shipped", customer_contact="9934159834", customer_email="b@x.example", **base),
            Order(order_no="GEMC-3", vendor_id=v2.id, status="Pending", customer_contact="9811100001", customer_email="c@x.example", **base),
            Order(order_no="GEMC-4", vendor_id=v2.id, status="Delivered", customer_contact="9811100002", customer_email="d@x.example", **base),
        ]
        db.add_all(rows)
        db.commit()
        self.ids = [r.id for r in rows]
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

    def get(self, path, **params):
        r = self.client.get(path, params=params, headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_the_tiles_count_each_status_and_follow_the_other_filters(self):
        c = self.get("/api/orders/status-counts")
        self.assertEqual((c["total"], c["counts"]["Pending"], c["counts"]["Shipped"], c["counts"]["Delivered"], c["counts"]["In Transit"]), (4, 2, 1, 1, 0))
        c = self.get("/api/orders/status-counts", vendor_id=self.v1)
        self.assertEqual((c["total"], c["counts"]["Pending"], c["counts"]["Shipped"]), (2, 1, 1))

    def test_a_tile_equals_the_rows_the_list_shows(self):
        counts = self.get("/api/orders/status-counts", vendor_id=self.v2)["counts"]
        listed = self.get("/api/orders", vendor_id=self.v2, status="Pending")
        self.assertEqual(listed["total"], counts["Pending"])

    def test_the_separate_boxes(self):
        self.assertEqual([o["order_no"] for o in self.get("/api/orders", order_id=self.ids[2])["items"]], ["GEMC-3"])
        self.assertEqual([o["order_no"] for o in self.get("/api/orders", mobile="+91 98313 27044")["items"]], ["GEMC-1"], "mobile with +91 and a stored space")
        self.assertEqual([o["order_no"] for o in self.get("/api/orders", email="b@x.example")["items"]], ["GEMC-2"])
        self.assertEqual([o["order_no"] for o in self.get("/api/orders", order_no="GEMC-4")["items"]], ["GEMC-4"])
        self.assertEqual([o["order_no"] for o in self.get("/api/orders", search="d@x.example")["items"]], ["GEMC-4"], "the quick search finds an email too")

    def test_an_exact_id_ignores_the_dates(self):
        found = self.get("/api/orders", order_id=self.ids[0], date_from="2020-01-01", date_to="2020-01-02")
        self.assertEqual(found["total"], 1)


if __name__ == "__main__":
    unittest.main()
