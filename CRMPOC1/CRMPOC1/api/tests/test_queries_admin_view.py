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
from app.models.user_query import UserQuery, UserQueryMessage, UserQueryRead
from app.security import create_access_token, hash_password
from app.seed import seed_roles


class AdminSeesSubAdminSideTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
        db = self.Session()
        seed_roles(db)
        self.users = {}
        for role in ("admin", "sub_admin", "engineer"):
            u = User(name=role, email=f"{role}@t.com", password_hash=hash_password("pw123456"), role=role, is_active=True)
            db.add(u)
            db.flush()
            self.users[role] = (u.id, u.role)
        self.qids = []
        for n in range(2):
            q = UserQuery(owner_id=self.users["engineer"][0], created_by=self.users["engineer"][0], subject=f"Q{n}", category="General", status="Open")
            db.add(q)
            db.flush()
            m = UserQueryMessage(query_id=q.id, sender_id=self.users["engineer"][0], body="help")
            db.add(m)
            db.flush()
            self.qids.append((q.id, m.id))
        db.commit()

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

    def tiles(self, role):
        uid, urole = self.users[role]
        token = create_access_token(subject=str(uid), extra_claims={"role": urole})
        r = self.client.get("/api/queries/dashboard", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_new_for_the_admin_follows_what_the_sub_admin_has_opened(self):
        self.assertEqual(self.tiles("admin")["tiles"]["new"], 2)
        self.assertTrue(self.tiles("admin")["as_sub_admin"])
        self.assertFalse(self.tiles("sub_admin")["as_sub_admin"])
        qid, mid = self.qids[0]
        with self.Session() as s:
            s.add(UserQueryRead(query_id=qid, user_id=self.users["sub_admin"][0], last_read_message_id=mid))
            s.commit()
        self.assertEqual(self.tiles("sub_admin")["tiles"]["new"], 1)
        self.assertEqual(self.tiles("admin")["tiles"]["new"], 1, "the Sub Admin opened one, so it is no longer new for the Admin")

    def test_the_admin_opening_it_does_not_count_as_the_sub_admin_opening_it(self):
        qid, mid = self.qids[1]
        with self.Session() as s:
            s.add(UserQueryRead(query_id=qid, user_id=self.users["admin"][0], last_read_message_id=mid))
            s.commit()
        self.assertEqual(self.tiles("admin")["tiles"]["new"], 2)


if __name__ == "__main__":
    unittest.main()
