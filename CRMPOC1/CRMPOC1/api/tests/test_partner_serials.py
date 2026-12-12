import os
import runpy
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import URL, create_engine, event, inspect, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("MYSQL_DATABASE_URL", "sqlite://")

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models import ItemMaster, Order, OrderItem, PartnerToken, User, Vendor
from app.partner_auth import token_digest
from app.schemas.partner_serials import PartnerAbility
from app.security import create_access_token, hash_password
from app.services.upload_access import SESSION_COOKIE


ADMIN = "/api/admin/partner-integrations"
DIRECT = "/api/serial-numbers/validate"
ORDER = "/api/serial-numbers/validate-by-order"
BULK = "/api/serial-numbers/validate-bulk"
OEM_VALIDATE = "/api/oem/validate-serial"
OEM_BLOCK = "/api/oem/block-serial"
OEM_UNBLOCK = "/api/oem/unblock-serial"
OEM_HEALTH = "/api/oem/health"
SERIAL_KEY = "test-only-serial-key"
SERIAL = {"materialCode": " PROD-001 ", "serialNumber": " 000123 ", "dealerCode": " DLR001 "}
OEM = {"MaterialCode": "PROD-001", "SerialNo": "000123", "DealerCode": "DLR001"}


class PartnerSerialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password_hash = hash_password("fixture-password")

    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        engine = create_engine(URL.create("sqlite", database=str(Path(temp) / "partners.sqlite3")))
        self.addCleanup(engine.dispose)
        self.engine = engine
        self.Session = sessionmaker(bind=engine, autoflush=False)
        Base.metadata.create_all(engine)
        self.enterContext(patch.object(settings, "partner_serial_access_key", SecretStr(SERIAL_KEY)))
        self.enterContext(patch.object(settings, "jwt_secret", "isolated-test-signing-key-for-partner-tests"))

        with self.Session.begin() as db:
            admin = User(name="Admin", email="admin@example.com", password_hash=self.password_hash, role="admin")
            operator = User(name="Operator", email="ops@example.com", password_hash=self.password_hash, role="sub_admin")
            dealer = Vendor(vendor_code="DLR001", name_of_firm="Dealer One")
            other = Vendor(vendor_code="DLR002", name_of_firm="Dealer Two")
            product = ItemMaster(item_code="PROD-001", item_name="Model One", is_active=True)
            second = ItemMaster(item_code="PROD-002", item_name="Model Two", is_active=True)
            db.add_all((admin, operator, dealer, other, product, second))
            db.flush()
            self.admin_id = admin.id
            self.operator_id = operator.id
            self.vendor_id = dealer.id
            self.other_vendor_id = other.id
            order = Order(order_no="MIGRATED-42", order_date=date(2026, 12, 12), vendor_id=dealer.id)
            other_order = Order(order_no="MIGRATED-43", order_date=date(2026, 12, 12), vendor_id=other.id)
            db.add_all((order, other_order))
            db.flush()
            self.order_id, self.other_order_id = order.id, other_order.id
            primary = OrderItem(order_id=order.id, item_id=product.id, serial_no=" 000123 ")
            fallback = OrderItem(order_id=order.id, item_code="PROD-001", serial_no_2="000007")
            missing = OrderItem(order_id=order.id, item_id=product.id)
            exact = OrderItem(order_id=order.id, item_id=product.id, serial_no="00A&17")
            foreign = OrderItem(order_id=other_order.id, item_id=product.id, serial_no="000321")
            db.add_all((primary, fallback, missing, exact, foreign))
            db.flush()
            self.primary_id, self.fallback_id = primary.id, fallback.id
            self.missing_id, self.foreign_id = missing.id, foreign.id

        def test_db():
            with self.Session() as db:
                yield db

        self.enterContext(patch.dict(app.dependency_overrides, {get_db: test_db}))
        self.client = TestClient(app, base_url="https://crm.test")
        self.addCleanup(self.client.close)
        self.admin = self.bearer(create_access_token(str(self.admin_id)))
        self.operator = self.bearer(create_access_token(str(self.operator_id)))
        created = self.client.post(ADMIN, json={"name": "Partner test", "vendor_ids": [self.vendor_id]}, headers=self.admin)
        self.assertEqual(created.status_code, 201, created.text)
        self.integration_id = created.json()["id"]
        self.token = self.issue(*PartnerAbility)
        self.partner = self.bearer(self.token["token"])
        self.serial = {**self.partner, "X-Access-Key": SERIAL_KEY}

    @staticmethod
    def bearer(token):
        return {"Authorization": f"Bearer {token}"}

    def issue(self, *abilities):
        response = self.client.post(
            f"{ADMIN}/{self.integration_id}/tokens",
            json={"abilities": [ability.value for ability in abilities], "expires_in_hours": 1},
            headers=self.admin,
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return response.json()

    def stock(self):
        with self.Session() as db:
            row = db.get(OrderItem, self.primary_id)
            return row.stock_status, row.blocked_at, row.blocked_by_dealer_code, row.unblocked_at

    def serial_call(self, path, payload, code):
        reply = self.client.post(path, json=payload, headers=self.serial)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(reply.json()["responseStatus"], code, reply.text)
        return reply.json()

    def oem_call(self, path, code, payload=OEM):
        reply = self.client.post(path, json=payload, headers=self.partner)
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertEqual(reply.json()["ResponseStatus"], code, reply.text)
        self.assertEqual(set(reply.json()), {"ResponseStatus", "ResponseMessage"})
        return reply.json()

    def test_swagger_documents_partner_bodies_and_auth(self):
        spec = app.openapi()
        schemes = spec["components"]["securitySchemes"]
        for scheme in ("CrmAdminBearer", "PartnerBearer"):
            self.assertEqual(schemes[scheme]["type"], "http")
            self.assertEqual(schemes[scheme]["scheme"], "bearer")
        admin_post = spec["paths"][ADMIN]["post"]
        self.assertEqual(admin_post["security"], [{"CrmAdminBearer": []}])
        self.assertIn("requestBody", admin_post)
        for path in (DIRECT, ORDER, BULK, OEM_VALIDATE, OEM_BLOCK, OEM_UNBLOCK):
            operation = spec["paths"][path]["post"]
            self.assertEqual(operation["security"], [{"PartnerBearer": []}])
            body = operation["requestBody"]["content"]["application/json"]
            self.assertTrue(body["example"])
            self.assertTrue(body["schema"]["properties"])
            access_keys = [param for param in operation.get("parameters", []) if param["name"] == "X-Access-Key"]
            if path in (DIRECT, ORDER, BULK):
                self.assertEqual(len(access_keys), 1)
                self.assertTrue(access_keys[0]["required"])
                self.assertEqual(access_keys[0]["in"], "header")
            else:
                self.assertEqual(access_keys, [])
                self.assertEqual(body["schema"]["properties"]["SerialNo"]["maxLength"], 15)
        bulk = spec["paths"][BULK]["post"]["requestBody"]["content"]["application/json"]["schema"]
        self.assertEqual(bulk["properties"]["items"]["items"]["required"], ["itemId"])

    def test_only_canonical_oem_paths_are_published(self):
        paths = app.openapi()["paths"]
        self.assertEqual(
            {path for path in paths if path.startswith("/api/oem/")},
            {OEM_VALIDATE, OEM_BLOCK, OEM_UNBLOCK, OEM_HEALTH},
        )
        for action in ("validate", "block", "unblock"):
            for path in (f"/api/{action}", f"/api/{action}-serial"):
                with self.subTest(path=path):
                    self.assertNotIn(path, paths)
                    self.assertEqual(self.client.post(path, json=OEM, headers=self.partner).status_code, 404)
        self.assertNotIn("/api/health", paths)
        self.assertEqual(self.client.get("/api/health").status_code, 404)

    def test_admin_boundary_and_login_token_alias(self):
        self.assertEqual(self.client.get(ADMIN).status_code, 401)
        self.assertEqual(self.client.get(ADMIN, headers=self.operator).status_code, 403)
        self.assertEqual(self.client.get(ADMIN, headers=self.partner).status_code, 401)
        self.assertEqual(self.client.get(ADMIN, headers=self.admin).json()[0]["vendor_ids"], [self.vendor_id])
        login = self.client.post("/api/auth/login", json={"email": "admin@example.com", "password": "fixture-password"})
        self.assertEqual(login.status_code, 200, login.text)
        self.assertEqual(login.json()["token"], login.json()["access_token"])
        issued = self.client.post(
            f"{ADMIN}/{self.integration_id}/tokens",
            json={"abilities": ["oem:validate"]},
            headers=self.bearer(login.json()["access_token"]),
        )
        self.assertEqual(issued.status_code, 201, issued.text)
        validated = self.client.post(OEM_VALIDATE, json=OEM, headers=self.bearer(issued.json()["token"]))
        self.assertEqual(validated.status_code, 200, validated.text)
        self.assertEqual(validated.json()["ResponseStatus"], 0)
        for headers in (
            self.bearer(login.json()["token"]),
            {"Cookie": f"{SESSION_COOKIE}={login.cookies[SESSION_COOKIE]}"},
        ):
            self.assertEqual(self.client.post(OEM_BLOCK, json=OEM, headers=headers).status_code, 401)
        self.assertEqual(self.client.get("/api/auth/me", headers=self.partner).status_code, 401)
        self.assertEqual(self.stock(), ("available", None, None, None))

    def test_invalid_missing_and_non_bearer_auth_on_every_post_path(self):
        for path in (DIRECT, ORDER, BULK, OEM_VALIDATE, OEM_BLOCK, OEM_UNBLOCK):
            for headers in ({}, {"Authorization": "Basic idcstf_abc"}, self.bearer("idcstf_" + "x" * 43), self.bearer("malformed")):
                with self.subTest(path=path, headers=headers):
                    reply = self.client.post(path, content="{bad json", headers={**headers, "Content-Type": "application/json"})
                    self.assertEqual(reply.status_code, 401, reply.text)
                    self.assertEqual(reply.headers["WWW-Authenticate"], "Bearer")
        self.assertEqual(self.stock(), ("available", None, None, None))

    def test_serial_access_key_and_ability_are_independent(self):
        for path, payload in ((DIRECT, SERIAL), (ORDER, {"orderId": self.order_id}), (BULK, {"orderId": self.order_id, "items": [{"itemId": self.primary_id}]})):
            for headers in (self.partner, {**self.partner, "X-Access-Key": "incorrect"}, {"X-Access-Key": SERIAL_KEY}):
                self.assertEqual(self.client.post(path, json=payload, headers=headers).status_code, 401)
        oem_only = self.issue(PartnerAbility.OEM_VALIDATE)
        headers = {**self.bearer(oem_only["token"]), "X-Access-Key": SERIAL_KEY}
        self.assertEqual(self.client.post(DIRECT, json=SERIAL, headers=headers).status_code, 403)
        self.assertEqual(self.client.post(OEM_BLOCK, json=OEM, headers=headers).status_code, 403)
        self.assertEqual(self.stock(), ("available", None, None, None))
        with patch.object(settings, "partner_serial_access_key", SecretStr("")):
            self.assertEqual(self.client.post(DIRECT, json=SERIAL, headers=self.serial).status_code, 401)

    def test_token_hash_expiry_revocation_and_rotation(self):
        old = self.issue(PartnerAbility.OEM_VALIDATE)
        replacement = self.issue(PartnerAbility.OEM_VALIDATE)
        with self.Session.begin() as db:
            stored = db.get(PartnerToken, old["id"])
            self.assertEqual(stored.secret_hash, token_digest(old["token"]))
            self.assertNotEqual(stored.secret_hash, old["token"])
            self.assertEqual(stored.issued_by_user_id, self.admin_id)
            db.get(PartnerToken, self.token["id"]).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        for token in (old, replacement, self.token):
            reply = self.client.post(OEM_VALIDATE, json=OEM, headers=self.bearer(token["token"]))
            self.assertEqual(reply.status_code, 401 if token is self.token else 200, reply.text)

        token_path = f"{ADMIN}/{self.integration_id}/tokens/{old['id']}"
        self.assertEqual(self.client.delete(token_path, headers=self.admin).status_code, 204)
        self.assertEqual(self.client.delete(token_path, headers=self.admin).status_code, 204)
        listed = self.client.get(f"{ADMIN}/{self.integration_id}/tokens", headers=self.admin).json()
        self.assertTrue(all("token" not in entry and "secret_hash" not in entry for entry in listed))
        self.assertEqual(self.client.post(OEM_VALIDATE, json=OEM, headers=self.bearer(old["token"])).status_code, 401)
        self.assertEqual(self.client.post(OEM_VALIDATE, json=OEM, headers=self.bearer(replacement["token"])).status_code, 200)
        self.assertEqual(self.client.delete(f"{ADMIN}/{self.integration_id}", headers=self.admin).status_code, 204)
        self.assertEqual(self.client.post(OEM_VALIDATE, json=OEM, headers=self.bearer(replacement["token"])).status_code, 401)
        self.assertEqual(self.client.post(
            f"{ADMIN}/{self.integration_id}/tokens", json={"abilities": ["oem:validate"]}, headers=self.admin,
        ).status_code, 409)

    def test_direct_response_contract_and_serial_matching(self):
        reply = self.serial_call(DIRECT, SERIAL, 0)
        self.assertEqual(reply, {
            "success": True, "responseStatus": 0, "message": "Serial is valid",
            "ResponseStatus": 0, "ResponseMessage": "Serial is valid",
            "data": {"materialCode": "PROD-001", "serialNumber": "000123", "dealerCode": "DLR001"},
        })
        self.serial_call(DIRECT, {"material_code": "prod-001", "serial_no": "000007", "dealer_code": "dlr001"}, 0)
        self.serial_call(DIRECT, {**SERIAL, "serialNumber": "00A&17"}, 0)
        for changes, status in (
            ({"serialNumber": "123"}, -3), ({"serialNumber": 123}, -6), ({"materialCode": "UNKNOWN"}, -2),
            ({"materialCode": "PROD-002"}, -4), ({"dealerCode": "UNKNOWN"}, -5), ({"materialCode": "  "}, -6),
        ):
            reply = self.serial_call(DIRECT, {**SERIAL, **changes}, status)
            self.assertFalse(reply["success"])
            self.assertNotIn("data", reply)
        self.assertIn("another dealer", self.serial_call(DIRECT, {**SERIAL, "serialNumber": "000321"}, -5)["message"])

    def test_dealer_scope_explicit_mapping_and_ambiguity(self):
        out_of_scope = {**OEM, "DealerCode": "DLR002", "SerialNo": "000321"}
        for path in (OEM_VALIDATE, OEM_BLOCK, OEM_UNBLOCK):
            self.assertEqual(self.client.post(path, json=out_of_scope, headers=self.partner).status_code, 403)
        self.assertEqual(self.client.post(ORDER, json={"orderId": self.other_order_id}, headers=self.serial).status_code, 403)
        self.assertEqual(self.client.post(
            BULK, json={"orderId": self.other_order_id, "items": [{"itemId": self.foreign_id}]}, headers=self.serial,
        ).status_code, 403)
        self.oem_call(OEM_VALIDATE, -5, {**OEM, "DealerCode": "PL01"})
        mapping_path = f"{ADMIN}/dealers/{self.vendor_id}/oem-code"
        self.assertEqual(self.client.put(mapping_path, json={"code": "PL01"}, headers=self.operator).status_code, 403)
        self.assertEqual(self.client.put(mapping_path, json={"code": "DLR002"}, headers=self.admin).status_code, 409)
        self.assertEqual(self.client.put(mapping_path, json={"code": "PL&01"}, headers=self.admin).status_code, 200)
        self.oem_call(OEM_VALIDATE, 0, {**OEM, "DealerCode": "PL&01"})
        self.assertEqual(self.client.put(mapping_path, json={"code": " PL01 "}, headers=self.admin).status_code, 200)
        self.oem_call(OEM_VALIDATE, 0, {**OEM, "DealerCode": "PL01"})
        with self.Session.begin() as db:
            db.add(Vendor(vendor_code="PL01", name_of_firm="Conflicting later vendor"))
            order = db.get(Order, self.other_order_id)
            product = db.scalar(select(ItemMaster).where(ItemMaster.item_code == "PROD-001"))
            db.add(OrderItem(order_id=order.id, item_id=product.id, serial_no_2=OEM["SerialNo"]))
        self.oem_call(OEM_BLOCK, -5, {**OEM, "DealerCode": "PL01"})
        self.assertIn("multiple", self.oem_call(OEM_BLOCK, -3)["ResponseMessage"])
        self.assertEqual(self.stock(), ("available", None, None, None))

    def test_by_order_and_bulk(self):
        first = self.serial_call(ORDER, {"orderId": self.order_id}, 0)
        self.assertEqual(first["data"]["itemId"], self.primary_id)
        second = self.serial_call(ORDER, {"orderId": "MIGRATED-42", "itemId": self.fallback_id}, 0)
        self.assertEqual(second["data"]["serialNumber"], "000007")
        self.assertEqual(second["data"]["orderNo"], "MIGRATED-42")
        self.serial_call(ORDER, {"orderId": self.order_id, "itemId": self.foreign_id}, -3)
        self.serial_call(ORDER, {"orderId": 999999}, -3)
        item_ids = [self.fallback_id, self.foreign_id, self.fallback_id, self.missing_id]
        result = self.serial_call(BULK, {"orderId": self.order_id, "items": [{"itemId": i} for i in item_ids]}, 0)
        self.assertEqual(result["summary"], {"total": 4, "valid": 2, "invalid": 2})
        self.assertEqual([row["itemId"] for row in result["results"]], item_ids)
        self.assertEqual([row["responseStatus"] for row in result["results"]], [0, -3, 0, -3])
        self.serial_call(BULK, {"orderId": self.order_id, "items": []}, -6)
        large_batch = [{"itemId": i} for i in range(10_000, 10_501)] + [{"itemId": self.primary_id}]
        result = self.serial_call(BULK, {"orderId": self.order_id, "items": large_batch}, 0)
        self.assertEqual(result["summary"], {"total": 502, "valid": 1, "invalid": 501})
        self.assertEqual(result["results"][-1]["itemId"], self.primary_id)

    def test_oem_contract_and_repeat_calls(self):
        self.oem_call(OEM_VALIDATE, 0)
        self.oem_call(OEM_VALIDATE, -6, {**OEM, "SerialNo": "1" * 16})
        self.oem_call(OEM_VALIDATE, -2, {**OEM, "MaterialCode": "UNKNOWN"})
        self.oem_call(OEM_VALIDATE, -3, {**OEM, "SerialNo": "123"})
        self.oem_call(OEM_VALIDATE, -4, {**OEM, "MaterialCode": "PROD-002"})
        self.oem_call(OEM_BLOCK, -5, {**OEM, "SerialNo": "000321"})
        self.oem_call(OEM_BLOCK, 0)
        blocked = self.stock()
        self.assertEqual((blocked[0], blocked[2]), ("blocked", "DLR001"))
        self.assertIsNotNone(blocked[1])
        self.oem_call(OEM_VALIDATE, -1)
        self.serial_call(DIRECT, SERIAL, -1)
        self.serial_call(ORDER, {"orderId": self.order_id}, -1)
        self.oem_call(OEM_BLOCK, -1)
        self.assertEqual(self.stock(), blocked)
        self.oem_call(OEM_UNBLOCK, 0)
        available = self.stock()
        self.assertEqual(available[:3], ("available", None, None))
        self.assertIsNotNone(available[3])
        self.oem_call(OEM_UNBLOCK, 0)
        self.assertEqual(self.stock(), available)

    def test_simultaneous_blocks_only_apply_one_transition(self):
        barrier = Barrier(2, timeout=10)

        def synchronize_writes(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("UPDATE order_items SET"):
                barrier.wait()

        event.listen(self.engine, "before_cursor_execute", synchronize_writes)
        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                futures = [executor.submit(self.client.post, OEM_BLOCK, json=OEM, headers=self.partner) for _ in range(2)]
                replies = [future.result(timeout=15) for future in futures]
        finally:
            event.remove(self.engine, "before_cursor_execute", synchronize_writes)
        self.assertEqual([reply.status_code for reply in replies], [200, 200])
        self.assertEqual(sorted(reply.json()["ResponseStatus"] for reply in replies), [-1, 0])
        self.assertEqual(self.stock()[0], "blocked")

    def test_public_health_and_dependency_failure(self):
        self.assertEqual(self.client.get(OEM_HEALTH).json(), {"status": "ok"})

        def fail_ping(conn, cursor, statement, parameters, context, executemany):
            if statement == "SELECT 1":
                raise OperationalError(statement, parameters, RuntimeError("internal database detail"))

        event.listen(self.engine, "before_cursor_execute", fail_ping)
        try:
            reply = self.client.get(OEM_HEALTH)
            self.assertEqual(reply.status_code, 503)
            self.assertEqual(reply.json(), {"status": "unavailable"})
        finally:
            event.remove(self.engine, "before_cursor_execute", fail_ping)


class PartnerSerialMigrationTests(unittest.TestCase):
    def test_upgrade_preserves_existing_order_item_and_sets_available(self):
        migration = runpy.run_path(str(Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0127_partner_serials.py"))
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as db:
            for table in ("users", "vendors", "order_items"):
                db.execute(text(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)"))
            db.execute(text("INSERT INTO order_items (id) VALUES (7)"))
            with Operations.context(MigrationContext.configure(db)):
                migration["upgrade"]()
                self.assertEqual(db.execute(text(
                    "SELECT stock_status, blocked_at, blocked_by_dealer_code, unblocked_at FROM order_items WHERE id=7"
                )).one(), ("available", None, None, None))
                self.assertIn("partner_tokens", inspect(db).get_table_names())
                migration["downgrade"]()
                self.assertEqual(db.scalar(text("SELECT id FROM order_items")), 7)
                self.assertEqual([column["name"] for column in inspect(db).get_columns("order_items")], ["id"])


if __name__ == "__main__":
    unittest.main()
