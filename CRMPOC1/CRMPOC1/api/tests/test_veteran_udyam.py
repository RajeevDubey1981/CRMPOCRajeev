from sales_base import SalesTestBase

from app.sales import secrets_box
from app.sales.models import SalesLead


def form(**kw):
    d = {"key": "k-0000001", "name": "Suresh Yadav", "mobile": "+91 98765 43210", "state": "Uttar Pradesh", "district": "Lucknow",
         "pincode": "226001", "category": "Ex-serviceman (Army / Navy / Air Force)", "premises": "Yes, owned",
         "investment": "Rs 10 to 20 lakh", "id_type": "Aadhaar number", "id_number": "1234 5678 9012", "want_whatsapp": True,
         "want_callback": True, "privacy_ok": True}
    d.update(kw)
    return d


class VeteranUdyamTests(SalesTestBase):
    def setUp(self):
        super().setUp()
        from app.sales import veteran
        veteran._HITS.clear()  # the per-address limit is process-wide; every test starts fresh

    def link(self, **kw):
        r = self.post("/api/sales/veteran/links", {"label": "District Sainik Board, Lucknow", "district": "Lucknow", "state": "Uttar Pradesh", "source": "District Sainik Board", **kw}, self.admin)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["code"]

    def apply(self, code, **kw):
        from app.sales import leads as L, veteran
        body = form(**kw)
        if "otp_token" not in kw:
            body["otp_token"] = veteran.make_token(L.norm_phone(body["mobile"]))
        return self.client.post(f"/api/public/veteran-udyam/{code}", json=body)

    def test_application_makes_one_lead_with_campaign_source_owner_and_task(self):
        code = self.link(owner_user_id=self.amit.id)
        r = self.apply(code)
        self.assertEqual(r.status_code, 200, r.text)
        ref = r.json()["reference"]
        self.assertTrue(ref.startswith("VU-"))
        lead = self.sdb.scalar(self.sdb.query(SalesLead).filter_by(application_ref=ref).statement)
        self.assertEqual(lead.campaign, "veteran_udyam")
        self.assertEqual(lead.source, "District Sainik Board")
        self.assertEqual(lead.requested_dealer_type, "CSD Dealer")
        self.assertEqual(lead.lead_type, "csd")
        self.assertEqual(lead.csd_tier, "retailer")
        self.assertEqual(lead.owner_user_id, self.amit.id)
        self.assertEqual(lead.application_stage, "new")
        self.assertIsNotNone(lead.follow_up_on)
        self.assertTrue(lead.consent_whatsapp)
        self.assertEqual(lead.consent_version, "2026-11-v1")

    def test_id_number_is_encrypted_and_only_last_four_kept_in_the_clear(self):
        code = self.link()
        ref = self.apply(code).json()["reference"]
        lead = self.sdb.query(SalesLead).filter_by(application_ref=ref).one()
        self.assertEqual(lead.id_last4, "9012")
        self.assertNotIn("1234", lead.id_sealed)
        self.assertEqual(secrets_box.unseal(lead.id_sealed)["number"], "123456789012")

    def test_retry_with_same_key_and_same_mobile_make_nothing_new(self):
        code = self.link()
        first = self.apply(code).json()["reference"]
        again = self.apply(code).json()
        self.assertEqual(again["reference"], first)
        other_key = self.apply(code, key="k-0000002").json()
        self.assertEqual(other_key["reference"], first)
        self.assertEqual(self.sdb.query(SalesLead).filter_by(campaign="veteran_udyam").count(), 1)

    def test_changed_district_is_flagged_without_resetting_the_application(self):
        code = self.link()
        ref = self.apply(code).json()["reference"]
        lead = self.sdb.query(SalesLead).filter_by(application_ref=ref).one()
        lead.application_stage = "approval"
        self.sdb.commit()
        r = self.apply(code, key="k-0000009", district="Kanpur")
        self.assertEqual(r.json().get("repeat"), True, r.text)
        self.sdb.expire_all()
        lead = self.sdb.query(SalesLead).filter_by(application_ref=ref).one()
        self.assertTrue(lead.territory_review)
        self.assertEqual(lead.application_stage, "approval")
        self.assertEqual(self.sdb.query(SalesLead).filter_by(campaign="veteran_udyam").count(), 1)

    def test_existing_open_lead_on_the_same_mobile_does_not_swallow_the_application(self):
        self.post("/api/sales/leads", {"name": "Suresh", "phone": "9876543210", "item": "Split AC"}, self.admin)
        code = self.link()
        self.apply(code)
        self.assertEqual(self.sdb.query(SalesLead).filter_by(campaign="veteran_udyam").count(), 1)
        self.assertEqual(self.sdb.query(SalesLead).count(), 2)

    def test_bad_input_and_bad_link_are_refused(self):
        code = self.link()
        self.assertEqual(self.apply(code, mobile="12345").status_code, 422)
        self.assertEqual(self.apply(code, pincode="22").status_code, 422)
        self.assertEqual(self.apply(code, privacy_ok=False).status_code, 422)
        self.assertEqual(self.apply(code, investment="Rs 5 lakh").status_code, 422)
        self.assertEqual(self.apply("nope").status_code, 404)

    def test_bot_field_makes_nothing_and_off_link_stops_working(self):
        code = self.link()
        self.apply(code, website="http://spam")
        self.assertEqual(self.sdb.query(SalesLead).filter_by(campaign="veteran_udyam").count(), 0)
        lid = self.get("/api/sales/veteran/links", self.admin).json()[0]["id"]
        self.client.post(f"/api/sales/veteran/links/{lid}/off", headers=self.h(self.admin))
        self.assertEqual(self.apply(code).status_code, 404)

    def test_one_address_cannot_flood_the_form(self):
        code = self.link()
        codes = [self.apply(code, key=f"flood-key-{i}", mobile=f"98765432{i:02d}").status_code for i in range(10)]
        self.assertEqual(codes.count(429), 2)

    def test_apply_needs_a_verified_mobile(self):
        code = self.link()
        self.assertEqual(self.apply(code, otp_token=None).status_code, 403)
        self.assertEqual(self.apply(code, otp_token="1.bad").status_code, 403)
        from app.sales import veteran
        other = veteran.make_token("9111111111")  # a token for another number does not work
        self.assertEqual(self.apply(code, otp_token=other).status_code, 403)

    def test_otp_send_verify_and_limits(self):
        from app.config import settings
        settings.veteran_otp_test_mode = True
        try:
            code = self.link()
            url = f"/api/public/veteran-udyam/{code}/otp"
            sent = self.client.post(url + "/send", json={"mobile": "9000011111"})
            self.assertEqual(sent.status_code, 200, sent.text)
            otp = sent.json()["test_code"]
            self.assertEqual(self.client.post(url + "/send", json={"mobile": "9000011111"}).status_code, 429)  # cooldown
            wrong = "000000" if otp != "000000" else "111111"
            self.assertEqual(self.client.post(url + "/verify", json={"mobile": "9000011111", "otp": wrong}).status_code, 400)
            ok = self.client.post(url + "/verify", json={"mobile": "+91 90000 11111", "otp": otp})
            self.assertEqual(ok.status_code, 200, ok.text)
            r = self.apply(code, mobile="9000011111", otp_token=ok.json()["token"])
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(self.client.post(url + "/send", json={"mobile": "12345"}).status_code, 422)
        finally:
            settings.veteran_otp_test_mode = False

    def test_three_wrong_tries_lock_the_code(self):
        from app.config import settings
        settings.veteran_otp_test_mode = True
        try:
            code = self.link()
            url = f"/api/public/veteran-udyam/{code}/otp"
            otp = self.client.post(url + "/send", json={"mobile": "9000022222"}).json()["test_code"]
            wrong = "000000" if otp != "000000" else "111111"
            for _ in range(3):
                self.client.post(url + "/verify", json={"mobile": "9000022222", "otp": wrong})
            locked = self.client.post(url + "/verify", json={"mobile": "9000022222", "otp": otp})
            self.assertEqual(locked.status_code, 400)
        finally:
            settings.veteran_otp_test_mode = False

    def _lead_id(self, code):
        ref = self.apply(code).json()["reference"]
        return self.sdb.query(SalesLead).filter_by(application_ref=ref).one().id

    def test_agreement_payment_live_are_locked_until_a_written_approval_is_attached(self):
        code = self.link(owner_user_id=self.amit.id)
        lid = self._lead_id(code)
        url = f"/api/sales/veteran/leads/{lid}/stage"
        self.assertEqual(self.post(url, {"stage": "screening"}, self.amit).status_code, 200)
        self.assertEqual(self.post(url, {"stage": "agreement"}, self.amit).status_code, 409)  # no approval yet
        self.assertEqual(self.post(url, {"stage": "approved", "approval_ref": "HQ/2026/11"}, self.amit).status_code, 403)  # not an approver
        self.assertEqual(self.post(url, {"stage": "approved"}, self.admin).status_code, 422)  # no written approval given
        ok = self.post(url, {"stage": "approved", "approval_ref": "Brig. X letter HQ/2026/11 dated 29 Nov 2026"}, self.admin)
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(self.post(url, {"stage": "agreement"}, self.amit).status_code, 200)
        self.assertEqual(self.post(url, {"stage": "live"}, self.amit).status_code, 409)  # money and stock not done

    def test_hold_needs_a_reason_and_only_an_approver_reopens(self):
        code = self.link(owner_user_id=self.amit.id)
        lid = self._lead_id(code)
        url = f"/api/sales/veteran/leads/{lid}/stage"
        self.assertEqual(self.post(url, {"stage": "hold"}, self.amit).status_code, 422)
        self.assertEqual(self.post(url, {"stage": "hold", "reason": "Premises not ready"}, self.amit).status_code, 200)
        self.assertEqual(self.post(url, {"stage": "screening"}, self.amit).status_code, 403)
        self.assertEqual(self.post(url, {"stage": "screening"}, self.admin).status_code, 200)

    def test_full_id_is_seen_only_by_an_approver_and_the_view_is_logged(self):
        code = self.link(owner_user_id=self.amit.id)
        lid = self._lead_id(code)
        url = f"/api/sales/veteran/leads/{lid}/show-id"
        self.assertEqual(self.post(url, {}, self.amit).status_code, 403)
        r = self.post(url, {}, self.admin)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["number"], "123456789012")
        lead = self.get(f"/api/sales/leads/{lid}", self.admin).json()
        self.assertEqual(lead["application"]["id_last4"], "9012")
        self.assertNotIn("123456789012", str(lead))

    def test_summary_and_campaign_filter(self):
        code = self.link(owner_user_id=self.amit.id)
        self._lead_id(code)
        self.post("/api/sales/leads", {"name": "Other", "phone": "9998887776", "item": "Split AC"}, self.admin)
        s = self.get("/api/sales/veteran/summary", self.admin).json()
        self.assertEqual(s["totals"]["applications"], 1)
        self.assertEqual(s["by_district_source"][0]["district"], "Lucknow")
        leads = self.get("/api/sales/leads?campaign=veteran_udyam&status=all", self.admin).json()["items"]
        self.assertEqual(len(leads), 1)
        self.assertEqual(leads[0]["application"]["stage"], "new")


    # ---------------- money, stock, conversion ----------------
    def _at_agreement(self, email="vet@example.com"):
        code = self.link(owner_user_id=self.amit.id)
        lid = self._lead_id(code)
        lead = self.sdb.get(SalesLead, lid)
        lead.email = email
        self.sdb.commit()
        url = f"/api/sales/veteran/leads/{lid}/stage"
        self.assertEqual(self.post(url, {"stage": "approved", "approval_ref": "Brig. X HQ/2026/11, 29 Nov 2026"}, self.admin).status_code, 200)
        self.assertEqual(self.post(url, {"stage": "agreement"}, self.amit).status_code, 200)
        return lid, url

    def _pay(self, lid, kind, who=None, **kw):
        body = {"kind": kind, "amount": 200000 if kind == "security" else 800000, "received_on": "2026-11-29", "mode": "Bank", "reference": "UTR1",
                "receipt_no": f"R-{kind}", **({"invoice_no": "INV-1"} if kind == "stock" else {})}
        body.update(kw)
        return self.post(f"/api/sales/veteran/leads/{lid}/payments", body, who or self.amit)

    def test_payments_are_locked_until_approval_and_recorded_apart(self):
        code = self.link(owner_user_id=self.amit.id)
        lid = self._lead_id(code)
        self.assertEqual(self._pay(lid, "security").status_code, 409)  # no approval, wrong stage
        lid, _ = self._at_agreement()
        self.assertEqual(self._pay(lid, "stock", invoice_no=None).status_code, 422)  # the stock invoice is needed
        self.assertEqual(self._pay(lid, "security").status_code, 201)
        self.assertEqual(self._pay(lid, "security").status_code, 409)  # one security at a time
        self.assertEqual(self._pay(lid, "stock").status_code, 201)
        self.assertEqual(self.sdb.get(SalesLead, lid).application_stage, "payment")

    def test_finance_verifies_never_the_recorder_and_stock_needs_money_first(self):
        lid, url = self._at_agreement()
        sec = self._pay(lid, "security").json()["payments"][0]["id"]
        stock = self._pay(lid, "stock").json()["payments"][1]["id"]
        self.assertEqual(self.post(f"/api/sales/veteran/payments/{sec}/verify", {}, self.amit).status_code, 403)  # no finance tick
        self.assertEqual(self.post(f"/api/sales/veteran/leads/{lid}/stock-ready", {"ref": "ORD-1"}, self.admin).status_code, 409)  # stock not verified
        self.assertEqual(self.post(f"/api/sales/veteran/payments/{sec}/verify", {}, self.admin).status_code, 200)
        self.assertEqual(self.post(f"/api/sales/veteran/payments/{stock}/verify", {}, self.admin).status_code, 200)
        self.assertEqual(self.post(url, {"stage": "live"}, self.amit).status_code, 409)  # stock not confirmed ready
        self.assertEqual(self.post(f"/api/sales/veteran/leads/{lid}/stock-ready", {"ref": "ORD-1"}, self.amit).status_code, 403)  # not Operations
        self.assertEqual(self.post(f"/api/sales/veteran/leads/{lid}/stock-ready", {"ref": "ORD-1"}, self.admin).status_code, 200)
        self.assertEqual(self.post(url, {"stage": "live"}, self.amit).status_code, 200)

    def test_the_person_who_recorded_a_payment_cannot_verify_it(self):
        lid, _ = self._at_agreement()
        pid = self._pay(lid, "security", who=self.admin).json()["payments"][0]["id"]
        self.assertEqual(self.post(f"/api/sales/veteran/payments/{pid}/verify", {}, self.admin).status_code, 403)
        self.assertEqual(self.post(f"/api/sales/veteran/payments/{pid}/verify", {}, self.sub).status_code, 200)

    def test_smaller_payment_does_not_unlock_going_live(self):
        lid, url = self._at_agreement()
        sec = self._pay(lid, "security", amount=50000).json()["payments"][0]["id"]
        stock = self._pay(lid, "stock").json()["payments"][1]["id"]
        for pid in (sec, stock):
            self.post(f"/api/sales/veteran/payments/{pid}/verify", {}, self.admin)
        self.post(f"/api/sales/veteran/leads/{lid}/stock-ready", {"ref": "ORD-1"}, self.admin)
        r = self.post(url, {"stage": "live"}, self.amit)
        self.assertEqual(r.status_code, 409)
        self.assertIn("security", r.json()["detail"])

    def test_reject_and_refund_the_security(self):
        lid, _ = self._at_agreement()
        sec = self._pay(lid, "security").json()["payments"][0]["id"]
        self.assertEqual(self.post(f"/api/sales/veteran/payments/{sec}/reject", {}, self.admin).status_code, 422)
        self.assertEqual(self.post(f"/api/sales/veteran/payments/{sec}/refund", {"amount": 1, "refund_ref": "X"}, self.admin).status_code, 409)  # not verified
        self.post(f"/api/sales/veteran/payments/{sec}/verify", {}, self.admin)
        self.assertEqual(self.post(f"/api/sales/veteran/payments/{sec}/refund", {"amount": 999999, "refund_ref": "B1"}, self.admin).status_code, 422)
        r = self.post(f"/api/sales/veteran/payments/{sec}/refund", {"amount": 200000, "refund_ref": "BANK-REF-77"}, self.admin)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["payments"][0]["refund_ref"], "BANK-REF-77")
        self.assertEqual(self.post(f"/api/sales/veteran/payments/{sec}/refund", {"amount": 1, "refund_ref": "B2"}, self.admin).status_code, 409)  # once

    def _go_live(self, email="vet@example.com"):
        lid, url = self._at_agreement(email=email)
        for kind in ("security", "stock"):
            r = self._pay(lid, kind)
            pid = [p for p in r.json()["payments"] if p["kind"] == kind][0]["id"]
            self.post(f"/api/sales/veteran/payments/{pid}/verify", {}, self.admin)
        self.post(f"/api/sales/veteran/leads/{lid}/stock-ready", {"ref": "ORD-1"}, self.admin)
        self.assertEqual(self.post(url, {"stage": "live"}, self.amit).status_code, 200)
        return lid

    def test_conversion_makes_one_csd_dealer_record_and_is_safe_to_retry(self):
        from app.models.partner_registration import PartnerRegistration
        lid = self._go_live()
        self.assertEqual(self.post(f"/api/sales/veteran/leads/{lid}/convert", {}, self.amit).status_code, 403)
        first = self.post(f"/api/sales/veteran/leads/{lid}/convert", {}, self.admin)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertTrue(first.json()["created"])
        again = self.post(f"/api/sales/veteran/leads/{lid}/convert", {}, self.admin).json()
        self.assertFalse(again["created"])
        self.assertEqual(again["registration_no"], first.json()["registration_no"])
        self.db.expire_all()
        rows = self.db.query(PartnerRegistration).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].partner_type, "CSD Dealer")
        self.assertIn("Army Appliance Store", rows[0].name)

    def test_conversion_needs_the_outlet_live_and_an_email(self):
        lid, _ = self._at_agreement(email=None)
        self.assertEqual(self.post(f"/api/sales/veteran/leads/{lid}/convert", {}, self.admin).status_code, 409)  # not live

    def test_existing_dealer_is_linked_and_keeps_its_classification(self):
        from app.models.partner_registration import PartnerRegistration
        self.db.add(PartnerRegistration(registration_no="PR-0001", access_token="tok1", partner_type="Gem Partner", email="gem@example.com", mobile="9876543210", name="Old Gem Firm"))
        self.db.commit()
        lid = self._go_live()
        r = self.post(f"/api/sales/veteran/leads/{lid}/convert", {}, self.admin).json()
        self.assertTrue(r["linked_existing"])
        self.assertEqual(r["partner_type"], "Gem Partner")
        self.db.expire_all()
        row = self.db.query(PartnerRegistration).one()
        self.assertEqual(row.partner_type, "Gem Partner")
        self.assertIn("Army Appliance Store", row.admin_remark)

    # ---------------- WhatsApp ----------------
    def _wa_on(self, sent):
        from app.config import settings
        from app.sales import army_messages
        self._saved = (settings.whatsapp_enabled, settings.wa_army_receipt_template, army_messages._post)
        settings.whatsapp_enabled, settings.wa_army_receipt_template = True, "army_receipt"
        army_messages._post = lambda to, tpl, params: (sent.append((to, tpl, params)) or (True, ""))
        self.addCleanup(self._wa_off)

    def _wa_off(self):
        from app.config import settings
        from app.sales import army_messages
        settings.whatsapp_enabled, settings.wa_army_receipt_template, army_messages._post = self._saved

    def test_receipt_goes_once_and_only_with_consent(self):
        sent = []
        self._wa_on(sent)
        code = self.link()
        ref = self.apply(code).json()["reference"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], "919876543210")
        self.assertEqual(sent[0][2][1], ref)
        self.apply(code)  # a retry
        self.apply(code, key="k-another-key")
        self.assertEqual(len(sent), 1)
        # no consent: nothing is sent, and the lead is told to follow up by call
        self.apply(code, key="k-nc-key1", mobile="9000077777", want_whatsapp=False)
        self.assertEqual(len(sent), 1)
        lead = self.sdb.query(SalesLead).filter_by(phone="9000077777").one()
        acts = " ".join(a.text for a in self.sdb.query(__import__("app.sales.models", fromlist=["SalesLeadActivity"]).SalesLeadActivity).filter_by(lead_id=lead.id))
        self.assertIn("no WhatsApp consent", acts)

    def test_stopped_number_and_missing_template_send_nothing(self):
        from app.models.whatsapp import WaConversation
        sent = []
        self._wa_on(sent)
        self.db.add(WaConversation(wa_phone="919000066666", opted_out=True))
        self.db.commit()
        code = self.link()
        self.apply(code, key="k-stop-key1", mobile="9000066666")
        self.assertEqual(sent, [])
        from app.config import settings
        settings.wa_army_receipt_template = ""
        self.apply(code, key="k-tpl-key01", mobile="9000055555")
        self.assertEqual(sent, [])

    def test_briefing_message_goes_when_the_briefing_is_booked(self):
        from app.config import settings
        sent = []
        self._wa_on(sent)
        settings.wa_army_briefing_template = "army_briefing"
        self.addCleanup(lambda: setattr(settings, "wa_army_briefing_template", ""))
        code = self.link(owner_user_id=self.amit.id)
        lid = self._lead_id(code)
        sent.clear()
        r = self.post(f"/api/sales/veteran/leads/{lid}/stage", {"stage": "briefing", "briefing_at": "5 Dec, 11 am"}, self.amit)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][1], "army_briefing")
        self.assertEqual(sent[0][2][1], "5 Dec, 11 am")

    # ---------------- inbound WhatsApp ----------------
    def _inbound(self, phone, text, name="Caller"):
        from app.models.whatsapp import WaConversation, WaMessage
        from app.sales import army_messages
        conv = self.db.query(WaConversation).filter_by(wa_phone=phone).first() or WaConversation(wa_phone=phone, contact_name=name)
        self.db.add(conv)
        self.db.flush()
        from datetime import datetime, timezone
        msg = WaMessage(conversation_id=conv.id, direction="in", msg_type="text", body=text, status="received", created_at=datetime.now(timezone.utc))
        self.db.add(msg)
        self.db.commit()
        army_messages.handle_inbound(self.db, conv.id, msg.id)

    def test_whatsapp_enquiry_becomes_an_application_the_form_then_completes(self):
        code = self.link()
        self._inbound("919822200001", "I want to apply for the INDcool Veteran Udyam Programme (Army Appliance Store).", "Subedar Rao")
        enq = self.sdb.query(SalesLead).filter_by(campaign="veteran_udyam").one()
        self.assertEqual(enq.source, "WhatsApp")
        self.assertEqual(enq.lead_type, "csd")
        self.assertIsNone(enq.applicant_category)
        ref = enq.application_ref
        r = self.apply(code, key="k-wa-form01", mobile="9822200001", name="Subedar Rao")
        self.assertEqual(r.json()["reference"], ref)
        self.sdb.expire_all()
        self.assertEqual(self.sdb.query(SalesLead).filter_by(campaign="veteran_udyam").count(), 1)
        self.assertEqual(self.sdb.get(SalesLead, enq.id).applicant_category, "Ex-serviceman (Army / Navy / Air Force)")

    def test_a_reply_from_an_applicant_reaches_the_owner_and_a_buyer_goes_to_sales(self):
        code = self.link(owner_user_id=self.amit.id)
        self.apply(code)
        self._inbound("919876543210", "Sir, when is my briefing?", "Suresh")
        lead = self.sdb.query(SalesLead).filter_by(campaign="veteran_udyam").one()
        from app.sales.models import SalesLeadActivity
        texts = [a.text for a in self.sdb.query(SalesLeadActivity).filter_by(lead_id=lead.id)]
        self.assertTrue(any("wrote on WhatsApp" in t for t in texts))
        # a buyer writing from the customer QR becomes an ordinary CSD lead, not an application
        self._inbound("919733300003", "I want to buy from the Army Appliance Store.", "Buyer")
        buyer = self.sdb.query(SalesLead).filter_by(phone="9733300003").one()
        self.assertEqual((buyer.lead_type, buyer.csd_tier, buyer.source), ("csd", "end", "Army Store customer QR"))
        self.assertIsNone(buyer.campaign)

    def test_settings_amounts_are_admin_only(self):
        self.assertEqual(self.get("/api/sales/veteran/settings", self.admin).json()["security"], 200000)
        self.assertEqual(self.client.put("/api/sales/veteran/settings", json={"security": 150000, "stock": 850000}, headers=self.h(self.amit)).status_code, 403)
        self.assertEqual(self.client.put("/api/sales/veteran/settings", json={"security": 150000, "stock": 850000}, headers=self.h(self.admin)).status_code, 200)
        self.assertEqual(self.get("/api/sales/veteran/settings", self.admin).json()["stock"], 850000)

    # ---------------- the INDcool website page ----------------
    def test_links_are_given_as_website_addresses(self):
        code = self.link()
        row = self.get("/api/sales/veteran/links", self.admin).json()[0]
        self.assertEqual(row["url"], f"https://www.indcool.in/army-store/?c={code}")
        from app.config import settings
        saved = settings.army_form_base_url
        settings.army_form_base_url = ""
        try:
            settings.app_public_url = "https://crm.example"
            self.assertEqual(self.get("/api/sales/veteran/links", self.admin).json()[0]["url"], f"https://crm.example/army-store/{code}")
        finally:
            settings.army_form_base_url = saved
            settings.app_public_url = ""

    def test_the_website_may_call_the_application_api_but_other_sites_may_not(self):
        code = self.link()
        url = f"/api/public/veteran-udyam/{code}/otp/send"
        ok = self.client.options(url, headers={"Origin": "https://www.indcool.in", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"})
        self.assertEqual(ok.status_code, 204)
        self.assertEqual(ok.headers["access-control-allow-origin"], "https://www.indcool.in")
        got = self.client.get(f"/api/public/veteran-udyam/{code}", headers={"Origin": "https://indcool.in"})
        self.assertEqual(got.headers["access-control-allow-origin"], "https://indcool.in")
        other = self.client.get(f"/api/public/veteran-udyam/{code}", headers={"Origin": "https://evil.example"})
        self.assertNotIn("access-control-allow-origin", other.headers)
        # the rest of the CRM does not get this
        crm = self.client.get("/api/sales/veteran/links", headers={**self.h(self.admin), "Origin": "https://www.indcool.in"})
        self.assertNotIn("access-control-allow-origin", crm.headers)
