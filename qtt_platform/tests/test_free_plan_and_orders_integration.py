"""Free plans and paying for orders (billing-server-changes.md 2, 5, 6, 7 · 16 Dec 2026). Needs a site; the gateway
is faked; everything is rolled back.

    bench --site <test-site> run-tests --app qtt_platform --module qtt_platform.tests.test_free_plan_and_orders_integration
"""

import hashlib
import hmac
import json
from unittest import mock

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, today

from qtt_platform import house
from qtt_platform.api import billing as api_billing
from qtt_platform.api import saas as api_saas
from qtt_platform.api import subscription as api_subscription
from qtt_platform.billing import service as billing_service
from qtt_platform.billing.gateways.base import OrderResult
from qtt_platform.billing.gateways.razorpay_gateway import RazorpayGateway
from qtt_platform.errors import QttApiError
from qtt_platform.subscription import service as subscription_service

P = "freeplan-"
SECRET = "test-key-secret"
OWNER = f"{P}owner@example.com"


class FreePlanAndOrdersTest(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		if not frappe.db.exists("User", OWNER):
			frappe.get_doc({"doctype": "User", "email": OWNER, "first_name": "Owner", "send_welcome_email": 0}).insert(
				ignore_permissions=True)
		self.product = frappe.get_doc({"doctype": "QTT Product", "product_key": "FREEPLANSCHOOL", "display_name": "School",
									   "app_name": "lms", "status": "active", "own_plans": 1,
									   "roles": [{"role_key": "Manager", "role_name": "Manager"}]}).insert(ignore_permissions=True).name
		frappe.local.qtt_own_plans = {}
		self.free = self._plan("FREEPLAN_STARTER", 0, free=1, public=1)
		self.closed = self._plan("FREEPLAN_PRO", 299, free=0, public=0)
		self.tenant = frappe.get_doc({"doctype": "QTT Tenant", "tenant_name": f"{P}One", "slug": f"{P}one", "owner_user": OWNER,
									  "status": "active"}).insert(ignore_permissions=True).name
		m = frappe.get_doc({"doctype": "QTT Tenant Membership", "tenant": self.tenant, "user": OWNER, "tenant_role": "Tenant Owner",
							"status": "active"}).insert(ignore_permissions=True)
		frappe.get_doc({"doctype": "QTT Product Access", "membership": m.name, "tenant": self.tenant, "product": self.product,
						"product_role": "Manager", "status": "active"}).insert(ignore_permissions=True)
		self.included = mock.patch.object(house, "all_included", return_value=True)
		self.included.start()

	def tearDown(self):
		self.included.stop()
		frappe.set_user("Administrator")
		frappe.local.qtt_own_plans, frappe.local.qtt_house = {}, {}
		frappe.db.rollback()

	def _plan(self, code, price, free, public, trial=0):
		return frappe.get_doc({"doctype": "QTT Plan", "plan_code": code, "product": self.product, "display_name": code,
							   "base_price": price, "is_free": free, "is_public": public, "billing_period": "monthly",
							   "trial_days": trial, "features": [{"feature_key": "max_students", "limit_value": "25"}]}).insert(
			ignore_permissions=True).name

	def _as_owner(self):
		frappe.set_user(OWNER)
		for module in (api_billing, api_subscription):
			p = mock.patch.object(module, "resolve_active_tenant", return_value=self.tenant)
			p.start()
			self.addCleanup(p.stop)

	def _gateway(self):
		g = RazorpayGateway()
		g.is_configured = mock.Mock(return_value=True)
		g.orders = {}

		def create_order(*, invoice_name, amount, currency):
			oid = f"order_F{frappe.generate_hash(length=12)}"
			g.orders[oid] = amount
			return OrderResult(gateway_order_id=oid, client_payload={"order_id": oid, "amount": int(amount * 100),
																	 "currency": currency, "key_id": "rzp_test_x"})

		g.create_order = create_order
		for p in (mock.patch.object(billing_service, "get_gateway", return_value=g),
				  mock.patch.object(billing_service, "payments_ready", return_value=True),
				  mock.patch.object(api_billing.billing_service, "payments_ready", return_value=True),
				  mock.patch("qtt_platform.billing.gateways.razorpay_gateway.get_decrypted_password", return_value=SECRET)):
			p.start()
			self.addCleanup(p.stop)
		return g

	def _bill(self, amount=500):
		inv = billing_service.create_invoice(self.tenant, [{"description": "Places", "amount": amount}])
		frappe.db.set_value("QTT Invoice", inv.name, "currency", "INR")
		billing_service.issue_invoice(inv.name)
		return inv.name

	def _event(self, g, order, event="payment.captured", paise=None, pid=None):
		payment = {"id": pid or f"pay_F{frappe.generate_hash(length=12)}", "order_id": order, "currency": "INR",
				   "amount": int(g.orders[order] * 100) if paise is None else paise}
		return billing_service._process_order_webhook(g, json.dumps({"event": event, "payload": {"payment": {"entity": payment}}}).encode())

	def _status(self, inv):
		return frappe.db.get_value("QTT Invoice", inv, "status"), frappe.db.count("QTT Payment", {"invoice": inv})

	# ------------------------------------------------------------ 2. only payment.captured pays a bill

	def test_failed_then_captured_pays_once(self):
		g, inv = self._gateway(), self._bill()
		order = billing_service.create_payment_order(inv)["order_id"]
		self.assertEqual(self._event(g, order, "payment.failed")["ignored"], "payment.failed")
		self.assertEqual(self._status(inv), ("open", 0))
		self.assertEqual(self._event(g, order, "payment.authorized")["ignored"], "payment.authorized")
		self.assertEqual(billing_service.create_payment_order(inv)["order_id"], order)  # still payable, same order
		pid = f"pay_F{frappe.generate_hash(length=12)}"
		self._event(g, order, pid=pid)
		self.assertTrue(self._event(g, order, pid=pid)["already_processed"])  # sent twice
		self.assertEqual(self._status(inv), ("paid", 1))

	def test_other_amount_is_not_paid(self):
		g, inv = self._gateway(), self._bill()
		order = billing_service.create_payment_order(inv)["order_id"]
		self.assertTrue(self._event(g, order, paise=100)["mismatch"])
		self.assertEqual(self._status(inv), ("open", 0))
		self.assertTrue(frappe.db.exists("QTT Audit Log", {"event_type": "payment_mismatch", "tenant": self.tenant}))

	def test_paid_after_cancelled_and_paid_twice(self):
		g, inv = self._gateway(), self._bill()
		order = billing_service.create_payment_order(inv)["order_id"]
		frappe.db.set_value("QTT Invoice", inv, "status", "void")
		self._event(g, order)
		self.assertEqual(self._status(inv), ("paid", 1))  # the money is kept, the bill paid
		self.assertTrue(frappe.db.exists("QTT Audit Log", {"event_type": "payment_received_late", "tenant": self.tenant}))
		second = f"order_F{frappe.generate_hash(length=12)}"  # an older second order for the same bill
		g.orders[second] = 500
		frappe.get_doc({"doctype": "QTT Payment Transaction", "invoice": inv, "gateway": "razorpay", "gateway_reference": second,
						"status": "created"}).insert(ignore_permissions=True)
		self._event(g, second)
		self.assertEqual(self._status(inv), ("paid", 2))
		self.assertTrue(frappe.db.exists("QTT Audit Log", {"event_type": "payment_duplicate", "tenant": self.tenant}))

	def test_confirm_invoice_payment(self):
		g, inv = self._gateway(), self._bill()
		self._as_owner()
		order = api_billing.create_payment_order(self.tenant, inv)["order_id"]
		pid = f"pay_F{frappe.generate_hash(length=12)}"
		sig = hmac.new(SECRET.encode(), f"{order}|{pid}".encode(), hashlib.sha256).hexdigest()
		g.fetch_payment = mock.Mock(return_value={"id": pid, "order_id": order, "status": "authorized", "amount": 50000, "currency": "INR"})
		self.assertEqual(api_billing.confirm_invoice_payment(inv, order, pid, sig)["error"]["code"], "PAYMENT_NOT_CONFIRMED")
		g.fetch_payment.return_value = {**g.fetch_payment.return_value, "status": "captured"}
		self.assertEqual(api_billing.confirm_invoice_payment(inv, order, pid, "bad")["error"]["code"], "INVALID_SIGNATURE")
		out = api_billing.confirm_invoice_payment(inv, order, pid, sig)
		self.assertEqual(out["data"]["status"], "paid")
		self.assertEqual(api_billing.confirm_invoice_payment(inv, order, pid, sig)["data"]["status"], "paid")  # again
		self.assertEqual(self._status(inv), ("paid", 1))

	def test_gateway_off_says_so_with_a_code(self):
		inv = self._bill()
		self._as_owner()
		with mock.patch.object(api_billing.billing_service, "payments_ready", return_value=False):
			with self.assertRaises(frappe.ValidationError) as caught:
				api_billing.create_payment_order(self.tenant, inv)
		self.assertNotIn("configured", str(caught.exception))
		self.assertEqual(frappe.local.response.pop("error_code", None), "PAYMENT_NOT_AVAILABLE")

	# ------------------------------------------------------------ 5, 6. free for life; closed plans

	def test_closed_plans_cant_be_taken(self):
		with self.assertRaises(QttApiError):
			api_saas._resolve_plan(self.product, "FREEPLAN_PRO")
		self.assertEqual(api_saas._resolve_plan(self.product, "FREEPLAN_STARTER").name, self.free)
		sub = subscription_service.create_subscription(self.tenant, self.product, self.free)
		self.assertEqual((sub.status, sub.trial_end), ("active", None))
		self._as_owner()
		out = api_subscription.change_plan(product=self.product, new_plan="FREEPLAN_PRO")
		self.assertEqual(out["error"]["code"], "INVALID_PLAN")
		self.assertEqual(subscription_service.get_current_subscription(self.tenant, self.product).plan, self.free)

	def test_free_plan_never_paused_nor_asked_to_pay(self):
		sub = subscription_service.create_subscription(self.tenant, self.product, self.free)
		frappe.db.set_value("QTT Product Subscription", sub.name, {"status": "trialing", "trial_start": add_days(today(), -14),
																   "trial_end": add_days(today(), -7)})
		billing_service.expire_stale_trials()
		self.assertEqual(frappe.db.get_value("QTT Product Subscription", sub.name, ["status", "trial_end"]), ("active", None))
		self._as_owner()
		self.assertEqual(api_billing.start_subscription_checkout(self.product)["error"]["code"], "PLAN_IS_FREE")

	def test_start_own_plans_turns_free_schools_on(self):
		frappe.db.set_value("QTT Product", self.product, "own_plans", 0)
		frappe.local.qtt_own_plans = {}
		self.included.stop()
		self.included = mock.patch.object(house, "all_included", return_value=True)
		self.included.start()
		old = subscription_service.create_subscription(self.tenant, self.product, self.closed)
		self.assertEqual(str(old.current_period_end)[:4], "2099")  # kept open while the switch is off
		with mock.patch.object(frappe.db, "commit"):
			shown = house.start_own_plans(self.product)["businesses"]
			self.assertIn("closed plan", shown[0]["change"])
			house.start_own_plans(self.product, dry_run=0)
		now = subscription_service.get_current_subscription(self.tenant, self.product)
		self.assertEqual((now.plan, now.status, now.trial_end), (self.free, "active", None))
