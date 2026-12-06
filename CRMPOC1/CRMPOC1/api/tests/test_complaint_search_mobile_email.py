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
from app.models.complaint import Complaint
from app.security import create_access_token, hash_password
from app.seed import seed_roles


class ComplaintSearchTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
        db = self.Session()
        seed_roles(db)
        self.admin = User(name="Admin", email="a@t.com", password_hash=hash_password("pw123456"), role="admin", is_active=True)
        db.add(self.admin)
        base = dict(query_type="Service", status="New", comp_date=date(2026, 11, 17))
        db.add_all([
            Complaint(comp_no="IDC_1", customer_name="Birsa University", customer_mobile="9831327044,9934159834", customer_email="purchase@bau.example", **base),
            Complaint(comp_no="IDC_2", customer_name="Other Person", customer_mobile="98765 43210", customer_email="other@example.com", **base),
        ])
        db.commit()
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

    def find(self, **params):
        r = self.client.get("/api/complaints", params=params, headers={"Authorization": f"Bearer {self.token}"})
        self.assertEqual(r.status_code, 200, r.text)
        return sorted(row["comp_no"] for row in r.json()["items"])

    def test_mobile_as_people_type_it(self):
        self.assertEqual(self.find(mobile="9934159834"), ["IDC_1"], "the second of two stored numbers")
        self.assertEqual(self.find(mobile="+91 98313 27044"), ["IDC_1"], "with +91 and spaces")
        self.assertEqual(self.find(mobile="9876543210"), ["IDC_2"], "a stored number that has a space in it")

    def test_name_and_mobile_together_and_email(self):
        self.assertEqual(self.find(customer_name="Birsa", mobile="9831327044"), ["IDC_1"], "both boxes filled used to match nothing")
        self.assertEqual(self.find(email="bau.example"), ["IDC_1"])
        self.assertEqual(self.find(customer_name="other@example.com"), ["IDC_2"], "an email typed into the name box")
        self.assertEqual(self.find(customer_name="Birsa", mobile="9876543210"), [])


if __name__ == "__main__":
    unittest.main()
