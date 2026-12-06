from __future__ import annotations

import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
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
from app.models.installation import InstallationRequest, InstallationStatusLog
from app.models.service import ServiceRequest, ServiceStatusLog
from app.security import create_access_token, hash_password
from app.seed import seed_roles
from app.services import service_closure as closure


class RejectAndDocumentWindowTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
        self.db = self.Session()
        seed_roles(self.db)
        self.admin = self._user("a@t.com", "admin")
        self.engineer = self._user("e@t.com", "engineer")
        s = ServiceRequest(request_no="SRV_R1", status="Service Team Review", customer_name="Cust", customer_mobile="9000000001",
                           customer_email="c@example.com", request_date=date(2026, 11, 15), document_access_token="tok-1")
        self.db.add(s)
        self.db.flush()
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
        self.mails = []
        patcher = mock.patch.object(closure, "send_email", lambda to, subject, h, t, template=None: self.mails.append((to, template, t)) or True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        app.dependency_overrides.clear()
        self.db.close()

    def _user(self, email, role):
        u = User(name=role, email=email, password_hash=hash_password("pw123456"), role=role, is_active=True)
        self.db.add(u)
        self.db.flush()
        return u

    def h(self, user):
        return {"Authorization": f"Bearer {create_access_token(subject=str(user.id), extra_claims={'role': user.role})}"}

    def reject(self, user, **body):
        payload = {"reason": "no_fault", "remarks": "internal note only here", **body}
        return self.client.post(f"/api/services/{self.sid}/reject", json=payload, headers=self.h(user))

    def test_reject_closes_for_good_mails_the_customer_and_is_in_the_audit(self):
        self.assertEqual(self.reject(self.engineer).status_code, 404, "an engineer with nothing on it cannot even see it")
        self.assertEqual(self.reject(self.admin, remarks="short").status_code, 400)
        r = self.reject(self.admin)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["status"], "Rejected")
        self.assertIsNotNone(r.json()["rejected_at"])
        to, template, text = self.mails[0]
        self.assertEqual((to, template), ("c@example.com", "service_rejected"))
        self.assertIn("No fault was found", text)
        self.assertNotIn("internal note", text)
        self.assertEqual(self.reject(self.admin).status_code, 409)
        again = self.client.post(f"/api/services/{self.sid}/documents/request-link", headers=self.h(self.admin))
        self.assertEqual(again.status_code, 409, again.text)
        self.assertEqual(self.client.get("/api/services/public/tok-1").status_code, 410)
        audit = self.client.get(f"/api/services/{self.sid}/audit", headers=self.h(self.admin))
        self.assertEqual(audit.status_code, 200, audit.text)
        self.assertIn("Rejected", [e["action"] for e in audit.json()["entries"]])

    def test_two_reminders_then_expiry_rejects_an_idle_request(self):
        sent = self.client.post(f"/api/services/{self.sid}/documents/request-link", headers=self.h(self.admin))
        self.assertEqual(sent.status_code, 200, sent.text)
        self.mails.clear()
        start = datetime.now(timezone.utc)
        with self.Session() as s:
            for hours in (1, 25, 26, 41, 42):
                closure.process_document_windows(s, start + timedelta(hours=hours))
            self.assertEqual([m[1] for m in self.mails], ["service_document_reminder"] * 2)
            closure.process_document_windows(s, start + timedelta(hours=49))
            closure.process_document_windows(s, start + timedelta(hours=60))
            self.assertEqual([m[1] for m in self.mails], ["service_document_reminder"] * 2 + ["service_document_expired"])
            row = s.get(ServiceRequest, self.sid)
            self.assertEqual(row.status, "Rejected")
            self.assertIsNotNone(row.rejected_at)
            token = row.document_access_token
            actions = list(s.scalars(select(ServiceStatusLog.action)))
        self.assertIn("Document reminder 2 sent", actions)
        self.assertEqual(self.client.get(f"/api/services/public/{token}").status_code, 410)

    def test_a_request_someone_is_working_on_is_not_rejected_by_the_clock(self):
        with self.Session() as s:
            row = s.get(ServiceRequest, self.sid)
            row.status, row.assigned_engineer_id = "Assigned", self.engineer.id
            closure.start_document_window(row)
            s.commit()
            closure.process_document_windows(s, datetime.now(timezone.utc) + timedelta(hours=49))
            self.assertEqual((s.get(ServiceRequest, self.sid).status, s.get(ServiceRequest, self.sid).rejected_at), ("Assigned", None))

    def test_installation_reminds_expires_and_can_be_rejected(self):
        now = datetime.now(timezone.utc)
        with self.Session() as s:
            inst = InstallationRequest(customer_name="Cust", contact_number="9000000001", customer_email="c@example.com", status="Document Requested",
                                       source="callcenter", document_access_token="tok-i", document_access_token_expires_at=now + timedelta(hours=48))
            old = InstallationRequest(customer_name="Old", contact_number="9000000002", customer_email="o@example.com", status="Document Requested",
                                      source="callcenter", document_access_token="tok-o", document_access_token_expires_at=now - timedelta(days=20))
            s.add_all([inst, old])
            s.commit()
            iid = inst.id
            for hours in (25, 41, 49):
                closure.process_installation_windows(s, now + timedelta(hours=hours))
            self.assertEqual([m[1] for m in self.mails], ["service_document_reminder"] * 2 + ["service_document_expired"])
            self.assertNotIn("o@example.com", [m[0] for m in self.mails], "no backlog mail to old requests")
            self.assertEqual(s.get(InstallationRequest, iid).status, "Rejected")
            self.assertIn("Rejected", list(s.scalars(select(InstallationStatusLog.action))))
        audit = self.client.get(f"/api/installations/{iid}/audit", headers=self.h(self.admin))
        self.assertEqual(audit.status_code, 200, audit.text)
        again = self.client.post(f"/api/installations/{iid}/reject", json={"reason": "resolved", "remarks": "already closed one"}, headers=self.h(self.admin))
        self.assertEqual(again.status_code, 409, again.text)


if __name__ == "__main__":
    unittest.main()
