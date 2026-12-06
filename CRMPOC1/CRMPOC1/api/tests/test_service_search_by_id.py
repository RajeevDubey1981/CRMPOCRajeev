from __future__ import annotations

import os
import sys
import unittest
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
from app.models.complaint import Complaint
from app.models.service import ServiceRequest
from app.security import create_access_token, hash_password
from app.seed import seed_roles


class ServiceSearchByIdTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
        db = self.Session()
        seed_roles(db)
        self.admin = User(name="Admin", email="a@t.com", password_hash=hash_password("pw123456"), role="admin", is_active=True)
        db.add(self.admin)
        comp = Complaint(comp_no="IDC_9", customer_name="Linked Person", customer_mobile="98765 43210", customer_email="linked@example.com", query_type="Service", status="New")
        db.add(comp)
        db.flush()
        from datetime import date
        for n in range(1, 4):
            db.add(ServiceRequest(request_no=f"SRV_{n}00{n}", status="New", customer_name=f"Cust {n}", customer_mobile=f"90000000{n}0",
                                  customer_email=f"c{n}@example.com", request_date=date(2026, 11, n),
                                  complaint_id=comp.id if n == 3 else None))
        db.commit()
        self.ids = [r.id for r in db.query(ServiceRequest).order_by(ServiceRequest.id)]
        self.token = create_access_token(subject=str(self.admin.id), extra_claims={"role": "admin"})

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

    def search(self, text):
        r = self.client.get("/api/services", params={"search": text}, headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(r.status_code, 200, r.text)
        return [row["id"] for row in r.json()["items"]]

    def test_the_numeric_id_finds_that_request(self):
        self.assertEqual(self.search(str(self.ids[1])), [self.ids[1]])

    def get(self, **params):
        r = self.client.get("/api/services", params=params, headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(r.status_code, 200, r.text)
        return sorted(row["id"] for row in r.json()["items"])

    def test_the_id_box_ignores_the_dates_and_the_others_work_on_their_own(self):
        self.assertEqual(self.get(id=self.ids[0], date_from="2026-12-01", date_to="2026-12-02"), [self.ids[0]])
        self.assertEqual(self.get(mobile="+91 90000000 20"), [self.ids[1]], "mobile typed with +91 and a space")
        self.assertEqual(self.get(email="c3@"), [self.ids[2]])
        self.assertEqual(self.get(customer_name="Cust 1", mobile="9000000010"), [self.ids[0]], "boxes work together")

    def test_mobile_and_email_on_the_linked_complaint_find_the_request(self):
        self.assertEqual(self.get(mobile="9876543210"), [self.ids[2]])
        self.assertEqual(self.get(email="linked@example.com"), [self.ids[2]])

    def test_request_number_still_works(self):
        self.assertEqual(self.search("SRV_2002"), [self.ids[1]])


if __name__ == "__main__":
    unittest.main()
