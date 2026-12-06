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
from app.services.csd_tier import CSD_TIERS_BY_MARKET, valid_csd_tier


class BuyerTypeRuleTests(unittest.TestCase):
    def test_every_market_has_its_own_types_and_each_fits_the_column(self):
        self.assertEqual(set(CSD_TIERS_BY_MARKET), {"gem", "csd", "retail", "dealer", "spare", "tender", "corp", "export"})
        for market, types in CSD_TIERS_BY_MARKET.items():
            for value in types:
                self.assertLessEqual(len(value), 20, (market, value))
                self.assertTrue(valid_csd_tier(market, value))

    def test_a_type_belongs_to_its_own_market_only(self):
        self.assertTrue(valid_csd_tier("csd", "retailer"))
        self.assertTrue(valid_csd_tier("gem", "seller"))
        self.assertFalse(valid_csd_tier("csd", "seller"))
        self.assertFalse(valid_csd_tier("retail", "retailer"))
        self.assertFalse(valid_csd_tier(None, "shop"))
        self.assertTrue(valid_csd_tier("retail", None), "no buyer type is still allowed")


class OrderBuyerTypeTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
        db = self.Session()
        seed_roles(db)
        admin = User(name="Admin", email="a@t.com", password_hash=hash_password("pw123456"), role="admin", is_active=True)
        db.add(admin)
        order = Order(order_no="GEMC-B1", order_date=date(2026, 11, 20), customer_name="Bank", customer_contact="9000000001", status="Pending")
        db.add(order)
        db.commit()
        self.oid = order.id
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

    def put(self, **body):
        return self.client.put(f"/api/orders/{self.oid}", json=body, headers={"Authorization": f"Bearer {self.token}"})

    def test_an_order_takes_the_buyer_type_of_its_market(self):
        ok = self.put(market="retail", csd_tier="shop")
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual((ok.json()["market"], ok.json()["csd_tier"]), ("retail", "shop"))
        self.assertEqual(self.put(market="dealer", csd_tier="shop").status_code, 400, "a retail type on the dealer market")
        self.assertEqual(self.put(market="dealer", csd_tier="distributor").status_code, 200)


if __name__ == "__main__":
    unittest.main()
