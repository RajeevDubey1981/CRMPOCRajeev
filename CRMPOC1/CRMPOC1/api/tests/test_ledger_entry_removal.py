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
from app.models.account_ledger import LedgerEntryDeletion
from app.models import User
from app.models.role import Permission, Role
from app.models.vendor import Vendor
from app.security import create_access_token, hash_password
from app.seed import seed_roles


class DeleteEntryTests(unittest.TestCase):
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
        other = {}
        for role in ("sub_admin", "accounts"):
            u = User(name=role, email=f"{role}@t.com", password_hash=hash_password("pw123456"), role=role, is_active=True)
            db.add(u)
            db.flush()
            r = db.query(Role).filter(Role.name == role).first()
            if r is not None:
                db.add(Permission(role_id=r.id, module="vendor_ledger", can_view=True, can_create=True, can_edit=True, can_delete=True, can_export=True))
            other[role] = u
        db.commit()
        self.tokens = {k: create_access_token(subject=str(u.id), extra_claims={"role": u.role}) for k, u in other.items()}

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

    def as_(self, who, method, path, **kw):
        token = self.token if who == "admin" else self.tokens[who]
        return getattr(self.client, method)(path, headers={"Authorization": f"Bearer {token}"}, **kw)

    def add(self, amount):
        r = self.as_("admin", "post", f"/api/ledger/vendor/{self.vid}/entries", json={"entry_type": "credit", "amount": amount, "description": "HDFC payment"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_admin_deletes_for_good_with_a_reason(self):
        self.as_("admin", "post", f"/api/ledger/vendor/{self.vid}/opening-balance", json={"amount": 1000, "entry_type": "credit", "as_of": "2026-04-01"})
        data = self.add(500)
        entry = next(e for e in data["entries"] if e["source_type"] == "manual")
        self.assertEqual(data["balance"], 1500)
        self.assertEqual(self.as_("admin", "post", f"/api/ledger/entries/{entry['id']}/delete", json={"reason": "short"}).status_code, 400)
        self.assertEqual(self.as_("admin", "post", f"/api/ledger/entries/{entry['id']}/delete", json={"reason": "Entered twice by mistake"}).status_code, 200)
        after = self.as_("admin", "get", f"/api/ledger/vendor/{self.vid}").json()
        self.assertEqual(after["balance"], 1000)
        self.assertFalse(any(e["id"] == entry["id"] for e in after["entries"]))
        self.assertEqual(self.as_("admin", "post", f"/api/ledger/entries/{entry['id']}/delete", json={"reason": "Entered twice by mistake"}).status_code, 404)
        with self.Session() as db:
            record = db.query(LedgerEntryDeletion).one()
            self.assertEqual((float(record.amount), record.reason), (500.0, "Entered twice by mistake"))

    def test_only_admin_and_not_for_system_entries(self):
        self.as_("admin", "post", f"/api/ledger/vendor/{self.vid}/opening-balance", json={"amount": 1000, "entry_type": "credit", "as_of": "2026-04-01"})
        data = self.add(500)
        manual = next(e for e in data["entries"] if e["source_type"] == "manual")
        opening = next(e for e in data["entries"] if e["source_type"] == "opening")
        for who in ("sub_admin", "accounts"):
            self.assertEqual(self.as_(who, "post", f"/api/ledger/entries/{manual['id']}/delete", json={"reason": "Entered twice by mistake"}).status_code, 403)
        self.assertEqual(self.as_("admin", "post", f"/api/ledger/entries/{opening['id']}/delete", json={"reason": "Entered twice by mistake"}).status_code, 400)
        self.assertFalse(opening["deletable"])
        self.assertTrue(manual["deletable"])

    def test_duplicate_entries_are_warned_blocked_and_flagged(self):
        url = f"/api/ledger/vendor/{self.vid}/entries"
        first = {"entry_type": "credit", "amount": 700, "description": "Bill 55"}
        self.assertEqual(self.as_("admin", "post", url, json=first).status_code, 200)
        same_ref = self.as_("admin", "post", url, json={**first, "confirm_duplicate": True})
        self.assertEqual(same_ref.status_code, 409)
        self.assertEqual(same_ref.json()["detail"]["code"], "same_reference")
        other = {"entry_type": "credit", "amount": 700, "description": "Bill 56"}
        warn = self.as_("admin", "post", url, json=other)
        self.assertEqual((warn.status_code, warn.json()["detail"]["code"]), (409, "same_day"))
        done = self.as_("admin", "post", url, json={**other, "confirm_duplicate": True})
        self.assertEqual(done.status_code, 200)
        flagged = [e for e in done.json()["entries"] if e["possible_duplicate"]]
        self.assertEqual(len(flagged), 2)
        self.assertEqual(self.as_("admin", "post", url, json={"entry_type": "credit", "amount": 701, "description": "Bill 57"}).status_code, 200)

    def test_a_possible_double_entry_can_be_marked_correct(self):
        url = f"/api/ledger/vendor/{self.vid}/entries"
        self.as_("admin", "post", url, json={"entry_type": "credit", "amount": 900, "description": "Bill A"})
        data = self.as_("admin", "post", url, json={"entry_type": "credit", "amount": 900, "description": "Bill B", "confirm_duplicate": True}).json()
        flagged = [e for e in data["entries"] if e["possible_duplicate"]]
        self.assertEqual(len(flagged), 2)
        self.assertEqual(self.as_("admin", "post", f"/api/ledger/entries/{flagged[0]['id']}/duplicate-ok").status_code, 200)
        after = self.as_("admin", "get", f"/api/ledger/vendor/{self.vid}").json()
        self.assertTrue(all(e["duplicate_checked_by"] for e in after["entries"] if e["possible_duplicate"]))
        other = self.as_("admin", "post", url, json={"entry_type": "credit", "amount": 5, "description": "Other"}).json()
        plain = next(e for e in other["entries"] if e["description"] == "Other")
        self.assertEqual(self.as_("admin", "post", f"/api/ledger/entries/{plain['id']}/duplicate-ok").status_code, 400)


if __name__ == "__main__":
    unittest.main()
