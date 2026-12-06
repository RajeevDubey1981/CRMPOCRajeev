from __future__ import annotations

import os
import sys
import unittest
from datetime import date, timedelta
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
from app.models.role import Permission, Role
from app.models.vendor import Vendor
from app.security import create_access_token, hash_password
from app.seed import seed_roles


class OpeningDateTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
        db = self.Session()
        seed_roles(db)
        self.admin = User(name="Admin", email="a@t.com", password_hash=hash_password("pw123456"), role="admin", is_active=True)
        db.add(self.admin)
        role = db.query(Role).filter(Role.name == "admin").first()
        db.add(Permission(role_id=role.id, module="vendor_ledger", can_view=True, can_create=True, can_edit=True, can_delete=True, can_export=True))
        vendor = Vendor(name_of_firm="V One", vendor_code="V1")
        db.add(vendor)
        db.commit()
        self.vid = vendor.id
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

    def post(self, **body):
        return self.client.post(f"/api/ledger/vendor/{self.vid}/opening-balance", json=body, headers={"Authorization": f"Bearer {self.token}"})

    def test_the_chosen_date_is_saved_and_shown(self):
        r = self.post(amount=50000, entry_type="credit", as_of="2026-04-01")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["opening_balance_date"], "2026-04-01")
        self.assertEqual(self.post(amount=60000, entry_type="credit", as_of="2026-04-05").json()["opening_balance_date"], "2026-04-05", "changeable")

    def test_a_future_date_is_refused(self):
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        self.assertEqual(self.post(amount=1, entry_type="credit", as_of=tomorrow).status_code, 400)


if __name__ == "__main__":
    unittest.main()
