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
from app.security import create_access_token, hash_password
from app.seed import seed_roles


class LedgerOrderViewTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
        db = self.Session()
        seed_roles(db)
        self.users = {}
        for role in ("admin", "accounts", "audit", "engineer"):
            u = User(name=role, email=f"{role}@t.com", password_hash=hash_password("pw123456"), role=role, is_active=True)
            db.add(u)
            db.flush()
            self.users[role] = u
        order = Order(order_no="GEMC-LEDGER-1", order_date=date(2026, 11, 27), customer_name="Bank", customer_contact="9000000000")
        db.add(order)
        db.commit()
        self.order_id = order.id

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

    def get(self, role):
        u = self.users[role]
        token = create_access_token(subject=str(u.id), extra_claims={"role": u.role})
        return self.client.get(f"/api/orders/{self.order_id}", headers={"Authorization": f"Bearer {token}"})

    def test_accounts_and_audit_can_read_the_order_from_a_ledger_line(self):
        for role in ("admin", "accounts", "audit"):
            r = self.get(role)
            self.assertEqual(r.status_code, 200, (role, r.text))
            self.assertEqual(r.json()["order_no"], "GEMC-LEDGER-1")

    def test_an_engineer_still_cannot(self):
        self.assertEqual(self.get("engineer").status_code, 404)


if __name__ == "__main__":
    unittest.main()
