"""get_active_tenant forgets a business the person is no longer in (live 15 Dec 2026: a school's membership was moved
to another person in Desk; the old owner's app still opened the school and every call was refused). Site test, run
under `bench run-tests`, rolled back."""

import frappe
from frappe.tests.utils import FrappeTestCase

from qtt_platform.api import session as api_session
from qtt_platform.tenant import context

P = "qtt-stale-"
A, B = f"{P}a@example.com", f"{P}b@example.com"


class TestActiveTenantStale(FrappeTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		for email in (A, B):
			if not frappe.db.exists("User", email):
				frappe.get_doc({"doctype": "User", "email": email, "first_name": "T", "send_welcome_email": 0,
								"user_type": "Website User"}).insert(ignore_permissions=True)

		def tenant(name):
			return frappe.get_doc({"doctype": "QTT Tenant", "tenant_name": f"{P}{name}", "slug": f"{P}{name}",
								   "status": "active", "owner_user": A}).insert(ignore_permissions=True).name

		self.t1, self.t2 = tenant("one"), tenant("two")
		self.m1 = frappe.get_doc({"doctype": "QTT Tenant Membership", "user": A, "tenant": self.t1, "status": "active",
								  "tenant_role": "Tenant Owner"}).insert(ignore_permissions=True).name

	def tearDown(self):
		for u in (A, B):
			context.clear_active_tenant(u)
		frappe.set_user("Administrator")
		frappe.db.rollback()

	def test_membership_moved_to_someone_else(self):
		frappe.set_user(A)
		context.switch_tenant(self.t1)
		self.assertEqual(api_session.get_active_tenant()["tenant"], self.t1)
		frappe.set_user("Administrator")
		frappe.db.set_value("QTT Tenant Membership", self.m1, "user", B)  # what was done in Desk
		frappe.set_user(A)
		self.assertIsNone(api_session.get_active_tenant())
		self.assertIsNone(frappe.cache().get_value(context._cache_key(A)))  # forgotten, not just hidden

	def test_falls_back_to_their_one_other_business(self):
		frappe.get_doc({"doctype": "QTT Tenant Membership", "user": A, "tenant": self.t2, "status": "active",
						"tenant_role": "Member"}).insert(ignore_permissions=True)
		frappe.set_user(A)
		context.switch_tenant(self.t1)
		frappe.set_user("Administrator")
		frappe.db.set_value("QTT Tenant Membership", self.m1, "status", "removed")
		frappe.set_user(A)
		self.assertEqual(api_session.get_active_tenant()["tenant"], self.t2)

	def test_still_a_member_keeps_their_choice(self):
		frappe.set_user(A)
		context.switch_tenant(self.t1)
		self.assertEqual(api_session.get_active_tenant()["tenant"], self.t1)
