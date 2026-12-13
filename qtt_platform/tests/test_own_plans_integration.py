"""A product billed by its own plans (HOUSE-01), checkout confirmation, cancel / resume, and the code limits per person
(13 Dec 2026). Needs a site; the gateway is faked; everything is rolled back.

    bench --site <test-site> run-tests --app qtt_platform --module qtt_platform.tests.test_own_plans_integration
"""

import hashlib
import hmac
import json
import time
from unittest import mock

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, today

from qtt_platform import house
from qtt_platform.api import billing as api_billing
from qtt_platform.api import dashboard as api_dashboard
from qtt_platform.api import subscription as api_subscription
from qtt_platform.api import verify
from qtt_platform.billing import service as billing_service
from qtt_platform.billing.gateways.razorpay_gateway import RazorpayGateway
from qtt_platform.subscription import service as subscription_service
from qtt_platform.tenant.guards import TenantInactive, require_tenant_membership

P = "ownplan-"
SECRET = "test-key-secret"
OWNER, ADMIN, OUTSIDER = (f"{P}{x}@example.com" for x in ("owner", "admin", "outsider"))


def _user(email):
	if not frappe.db.exists("User", email):
		frappe.get_doc({"doctype": "User", "email": email, "first_name": email.split("@")[0], "send_welcome_email": 0}).insert(
			ignore_permissions=True)


def _product(key):
	return frappe.get_doc({"doctype": "QTT Product", "product_key": key, "display_name": key, "app_name": "lms", "status": "active",
						   "roles": [{"role_key": "Manager", "role_name": "Manager"}]}).insert(ignore_permissions=True).name


def _plan(product, code, price, students="25"):
	return frappe.get_doc({"doctype": "QTT Plan", "plan_code": code, "product": product, "display_name": code, "base_price": price,
						   "billing_period": "monthly", "trial_days": 7, "is_public": 1,
						   "features": [{"feature_key": "max_students", "limit_value": students}]}).insert(ignore_permissions=True).name


class OwnPlansTest(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		for e in (OWNER, ADMIN, OUTSIDER):
			_user(e)
		self.school, self.office = _product("OWNPLANSCHOOL"), _product("OWNPLANOFFICE")
		self.starter, _ = _plan(self.school, "OWNPLAN_STARTER", 99), _plan(self.school, "OWNPLAN_PRO", 299)
		self.office_plan = _plan(self.office, "OWNPLAN_OFFICE", 50)
		self._own(1)
		self.included = mock.patch.object(house, "all_included", return_value=True)
		self.included.start()
		self.tenant = self._tenant("One", OWNER)
		self._join(self.tenant, ADMIN, "Tenant Admin")

	def tearDown(self):
		self.included.stop()
		frappe.set_user("Administrator")
		frappe.local.qtt_own_plans, frappe.local.qtt_house = {}, {}
		frappe.db.rollback()

	def _own(self, on):
		frappe.db.set_value("QTT Product", self.school, "own_plans", on)
		frappe.local.qtt_own_plans = {}

	def _tenant(self, name, owner):
		t = frappe.get_doc({"doctype": "QTT Tenant", "tenant_name": f"{P}{name}", "slug": f"{P}{name.lower()}", "owner_user": owner,
							"status": "trial"}).insert(ignore_permissions=True).name
		self._join(t, owner, "Tenant Owner")
		return t

	def _join(self, tenant, user, role):
		have = frappe.db.get_value("QTT Tenant Membership", {"tenant": tenant, "user": user})
		if have:
			return frappe.db.set_value("QTT Tenant Membership", have, {"tenant_role": role, "status": "active"})
		frappe.get_doc({"doctype": "QTT Tenant Membership", "tenant": tenant, "user": user, "tenant_role": role,
						"status": "active"}).insert(ignore_permissions=True)

	def _sub(self, product=None, plan=None):
		return subscription_service.create_subscription(self.tenant, product or self.school, plan or self.starter)

	def _as(self, user):
		frappe.set_user(user)
		for module in (api_billing, api_subscription):
			p = mock.patch.object(module, "resolve_active_tenant", return_value=self.tenant)
			p.start()
			self.addCleanup(p.stop)

	def _gateway(self, status="active"):
		g = RazorpayGateway()
		g.fetch_subscription_status = mock.Mock(return_value=status)
		g.is_configured = mock.Mock(return_value=True)
		g.cancel_subscription = mock.Mock(return_value=mock.Mock(status="cancelled"))
		for p in (mock.patch.object(billing_service, "get_gateway", return_value=g),
				  mock.patch("qtt_platform.billing.gateways.razorpay_gateway.get_decrypted_password", return_value=SECRET)):
			p.start()
			self.addCleanup(p.stop)
		return g

	def _sign(self, payment, sid):
		return hmac.new(SECRET.encode(), f"{payment}|{sid}".encode(), hashlib.sha256).hexdigest()

	# ------------------------------------------------------------ HOUSE-01

	def test_a_school_gets_its_plan_and_an_office_gets_everything(self):
		from qtt_platform.entitlement.engine import get_entitlements

		sub, office = self._sub(), self._sub(self.office, self.office_plan)
		self.assertEqual((sub.status, str(sub.trial_end)), ("trialing", str(add_days(today(), 7))))
		self.assertEqual(int(get_entitlements(self.tenant, self.school)["max_students"]), 25)
		self.assertEqual((office.status, str(office.current_period_end)[:4]), ("active", "2099"))
		sub.save(ignore_permissions=True)
		self.assertEqual(sub.status, "trialing")
		house.ensure_included(self.tenant)
		self.assertEqual(subscription_service.get_current_subscription(self.tenant, self.school).status, "trialing")

	def test_house_workspace_stays_open(self):
		frappe.db.set_value("QTT Tenant", self.tenant, "is_house", 1)
		frappe.local.qtt_house = {}
		self.assertTrue(house.included(self.tenant, self.school))
		self.assertEqual(str(self._sub().current_period_end)[:4], "2099")

	def test_start_own_plans(self):
		self._own(0)
		old = self._sub()
		self.assertEqual(str(old.current_period_end)[:4], "2099")
		with mock.patch.object(frappe.db, "commit"):
			shown = house.start_own_plans(self.school)
			self.assertEqual([b["tenant"] for b in shown["businesses"]], [self.tenant])
			self.assertEqual(str(frappe.db.get_value(house.SUB, old.name, "current_period_end"))[:4], "2099")
			self.assertFalse(frappe.db.get_value("QTT Product", self.school, "own_plans"))
			house.start_own_plans(self.school, trial_days=10, dry_run=0)
			sub = frappe.get_doc(house.SUB, old.name)
			self.assertEqual((sub.status, str(sub.trial_end)), ("trialing", str(add_days(today(), 10))))
			self.assertEqual(house.start_own_plans(self.school, dry_run=0)["businesses"], [])  # again: nothing to do

	def test_start_own_plans_with_a_pointer_to_nothing(self):
		sub = self._sub()
		frappe.db.delete(house.SUB, {"name": sub.name})
		self.assertEqual(house.start_own_plans(self.school)["businesses"], [])
		m = frappe.db.get_value("QTT Tenant Membership", {"tenant": self.tenant, "user": OWNER})
		frappe.get_doc({"doctype": "QTT Product Access", "membership": m, "tenant": self.tenant, "product": self.school,
						"product_role": "Manager", "status": "active"}).insert(ignore_permissions=True)
		with mock.patch.object(frappe.db, "commit"):
			out = house.start_own_plans(self.school, dry_run=0)["businesses"]
		self.assertEqual(out[0]["change"], "new subscription on the cheapest plan")
		self.assertEqual(subscription_service.get_current_subscription(self.tenant, self.school).status, "trialing")

	# ------------------------------------------------------------ checkout

	def test_confirm_checkout(self):
		sub = self._sub()
		sid = f"{P}sub_1"
		sub.db_set("razorpay_subscription_id", sid)
		self._gateway()
		self._as(OWNER)
		bad = api_billing.confirm_checkout("pay_1", sid, "0" * 64)
		self.assertEqual(bad["error"]["code"], "PAYMENT_NOT_CONFIRMED")
		self.assertEqual(api_billing.confirm_checkout("pay_1", "sub_other", self._sign("pay_1", "sub_other"))["error"]["code"],
						 "SUBSCRIPTION_NOT_FOUND")
		self.assertEqual(frappe.db.get_value(house.SUB, sub.name, "status"), "trialing")
		for _ in range(2):  # a second tap changes nothing
			out = api_billing.confirm_checkout("pay_1", sid, self._sign("pay_1", sid))
			self.assertTrue(out["success"], out)
			self.assertEqual((out["data"]["status"], out["data"]["payment_method_saved"]), ("active", True))
		self.assertEqual(frappe.db.count("QTT Webhook Event", {"gateway_subscription_id": sid}), 1)
		self._as(ADMIN)
		self.assertEqual(api_billing.confirm_checkout("pay_1", sid, self._sign("pay_1", sid))["error"]["code"], "BILLING_ROLE_REQUIRED")

	def test_checkout_says_nothing_about_the_server(self):
		self._sub()
		self._as(OWNER)
		with mock.patch.object(billing_service, "payments_ready", return_value=False):
			out = api_billing.start_subscription_checkout(self.school)
		self.assertEqual(out["error"]["code"], "PAYMENT_NOT_AVAILABLE")
		with mock.patch.object(billing_service, "payments_ready", side_effect=frappe.ValidationError("encryption_key in site_config")):
			out = api_billing.start_subscription_checkout(self.school)
		self.assertEqual(out["error"]["code"], "PAYMENT_NOT_AVAILABLE")
		self.assertNotIn("encryption", json.dumps(out))

	def test_charge_moves_the_period(self):
		sub = self._sub()
		sub.db_set({"status": "active"})
		sub.reload()
		start = int(time.time()) + 86400 * 30

		def payload(a, b):
			return {"payload": {"subscription": {"entity": {"current_start": a, "current_end": b}}}}

		billing_service._move_period(sub, payload(start, start + 86400 * 30))
		end = str(frappe.db.get_value(house.SUB, sub.name, "current_period_end"))
		self.assertGreater(end, str(add_days(today(), 55)))
		billing_service._move_period(sub, payload(start - 86400 * 60, start - 86400 * 30))
		self.assertEqual(str(frappe.db.get_value(house.SUB, sub.name, "current_period_end")), end)

	def test_invoice_line_without_a_subscription(self):
		inv = billing_service.create_invoice(self.tenant, [{"description": "Extra places", "amount": 25}])
		billing_service.issue_invoice(inv.name)
		self.assertEqual(frappe.db.get_value("QTT Invoice", inv.name, "status"), "open")

	# ------------------------------------------------------------ cancel, resume

	def test_cancel_and_resume_without_the_gateway(self):
		sub = self._sub()
		self._as(ADMIN)
		self.assertEqual(api_subscription.cancel(product=self.school)["error"]["code"], "BILLING_ROLE_REQUIRED")
		self._as(OWNER)
		out = api_subscription.cancel(product=self.school, reason="Too dear")
		self.assertTrue(out["success"], out)
		self.assertEqual((out["data"]["cancel_at_period_end"], out["data"]["effective_end_date"], out["data"]["gateway_cancelled"]),
						 (True, str(sub.trial_end), None))
		self.assertEqual(api_subscription.cancel(product=self.school)["error"]["code"], "CANCELLATION_PENDING")
		out = api_subscription.resume(self.school)
		self.assertEqual((out["data"]["needs_checkout"], out["data"]["cancel_at_period_end"]), (False, False))
		self.assertEqual(api_subscription.cancel(product="NO_SUCH")["error"]["code"], "SUBSCRIPTION_NOT_FOUND")

	def test_resume_after_the_gateway_was_told(self):
		sub = self._sub()
		sub.db_set({"razorpay_subscription_id": f"{P}sub_2", "status": "active"})
		g = self._gateway()
		self._as(OWNER)
		self.assertTrue(api_subscription.cancel(product=self.school)["data"]["gateway_cancelled"])
		g.cancel_subscription.assert_called_once()
		out = api_subscription.resume(self.school)
		self.assertTrue(out["data"]["needs_checkout"], out)
		self.assertFalse(frappe.db.get_value(house.SUB, sub.name, "razorpay_subscription_id"))

	def test_gateway_down_is_asked_again(self):
		sub = self._sub()
		sub.db_set({"razorpay_subscription_id": f"{P}sub_3", "status": "active"})
		g = self._gateway()
		g.cancel_subscription.side_effect = RuntimeError("down")
		self._as(OWNER)
		self.assertIs(api_subscription.cancel(product=self.school)["data"]["gateway_cancelled"], False)
		frappe.set_user("Administrator")
		g.cancel_subscription.side_effect = None
		self.assertIn(sub.name, billing_service.retry_gateway_cancellations())
		self.assertNotIn(sub.name, billing_service.retry_gateway_cancellations())

	# ------------------------------------------------------------ inactive account, masking

	def test_tenant_inactive(self):
		frappe.db.set_value("QTT Tenant", self.tenant, "status", "suspended")
		with self.assertRaises(TenantInactive) as e:
			require_tenant_membership(self.tenant, OWNER)
		self.assertIsInstance(e.exception, frappe.PermissionError)
		self.assertNotIn("QTT", str(e.exception))
		self.assertEqual(frappe.local.response["error_code"], "TENANT_INACTIVE")
		frappe.set_user(OWNER)
		with mock.patch.object(api_dashboard, "resolve_active_tenant", return_value=self.tenant):
			self.assertEqual(api_dashboard.get_dashboard(self.school)["error"]["code"], "TENANT_INACTIVE")

	def test_masked_method(self):
		self.assertEqual(billing_service.mask_method({"method": "upi", "vpa": "meena.rao@okbank"}),
						 {"kind": "upi", "label": "UPI · me•••@okbank"})
		self.assertEqual(billing_service.mask_method({"method": "card", "card": {"last4": "4242", "name": "Meena"}}),
						 {"kind": "card", "label": "Card ending 4242"})
		self.assertIsNone(billing_service.mask_method({}))

	# ------------------------------------------------------------ WhatsApp codes

	def test_code_limits_are_per_person(self):
		from qtt_platform.api import quick_login

		frappe.local.request_ip = "203.0.113.77"
		run = frappe.generate_hash(length=8)
		real = quick_login.hit
		n = iter(range(100, 1000))

		def send(user):
			with mock.patch.object(frappe, "session", frappe._dict(user=user)):
				return verify.send_code("whatsapp", f"+9198765{run and next(n):05d}", "my_number")

		with mock.patch.object(quick_login, "hit", lambda scope, ident, limit, *a, **k: real(f"{scope}{run}", ident, limit, force=True)), \
				mock.patch.object(verify, "_deliver"):
			for i in range(13):
				self.assertTrue(send(f"{run}{i}@example.com")["success"])
			one = [send(f"{run}one@example.com") for _ in range(11)]
			self.assertTrue(all(r["success"] for r in one[:10]))
			self.assertEqual(one[10]["error"]["code"], "TOO_MANY")

	def test_number_in_use(self):
		frappe.db.set_value("User", OUTSIDER, "mobile_no", "+919876500001")
		frappe.set_user(OWNER)
		token = verify.issue_token("my_number", "whatsapp", "+919876500001")
		self.assertEqual(verify.save_my_number("+919876500001", token)["error"]["code"], "NUMBER_IN_USE")
