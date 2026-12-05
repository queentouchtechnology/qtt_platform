"""Google sign-in (QuizMaster report, 3 Dec 2026): limits per account rather than per network, the ID token checked
against Google's keys here, joining with an invitation code after Google, and has_password for accounts made
through Google. Site tests: run with `bench run-tests --app qtt_platform --module qtt_platform.tests.test_google_sign_in`.
"""

import time
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests.utils import FrappeTestCase

from qtt_platform import quick_login_logic as logic
from qtt_platform.api import invitation as api_invitation
from qtt_platform.api import quick_login, verify

CLIENT = "web-client.apps.googleusercontent.com"
INVITEE = "qtt-google-invitee@example.com"
_PRODUCT = "QMP_LMS"


def _keys():
	from cryptography.hazmat.primitives import serialization
	from cryptography.hazmat.primitives.asymmetric import rsa

	key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
	private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
								serialization.NoEncryption()).decode()
	public = key.public_key().public_bytes(serialization.Encoding.PEM,
										   serialization.PublicFormat.SubjectPublicKeyInfo).decode()
	return private, public


PRIVATE, PUBLIC = _keys()
OTHER_PRIVATE, _OTHER_PUBLIC = _keys()


def token(private=PRIVATE, **claims):
	from google.auth import crypt, jwt

	now = int(time.time())
	body = {"iss": "https://accounts.google.com", "aud": CLIENT, "iat": now, "exp": now + 600,
			"email": INVITEE, "email_verified": True, "name": "Gita Google"}
	body.update(claims)
	return jwt.encode(crypt.RSASigner.from_string(private, "k1"), body).decode()


class GoogleSignInTest(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("QTT Product", _PRODUCT):
			frappe.get_doc({"doctype": "QTT Product", "product_key": _PRODUCT, "display_name": "QMP LMS", "app_name": "lms",
							"status": "active", "roles": [{"role_key": "Manager", "role_name": "Manager"}]}).insert(
				ignore_permissions=True)

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("qtt_google")
		self.certs = patch.object(quick_login, "_google_certs", return_value={"k1": PUBLIC})
		self.certs.start()
		self.on = patch.object(quick_login, "login_rules", return_value={"google": True, "google_client_id": CLIENT,
																		  "biometric": True})
		self.on.start()
		self.client = patch.object(quick_login, "google_client_id", return_value=CLIENT)
		self.client.start()

	def tearDown(self):
		for p in (self.certs, self.on, self.client):
			p.stop()
		frappe.set_user("Administrator")
		frappe.db.rollback(save_point="qtt_google")

	def test_token_checked_against_google_keys(self):
		self.assertEqual(quick_login.verified_claims(token())["email"], INVITEE)
		self.assertEqual(quick_login.verified_claims(token(OTHER_PRIVATE)), {"error": "invalid_token"})  # not Google's
		self.assertEqual(quick_login.verified_claims("not-a-token"), {"error": "invalid_token"})
		with self.assertRaises(logic.QuickLoginError) as e:
			quick_login.verified_claims(token(exp=int(time.time()) - 600, iat=int(time.time()) - 1200))
		self.assertEqual(e.exception.code, "GOOGLE_EXPIRED")

	def test_google_new_email_and_refusals(self):
		out = quick_login.google(token())
		self.assertTrue(out["success"], out)
		self.assertEqual((out["data"]["status"], out["data"]["email"]), ("new", INVITEE))
		self.assertEqual(verify.token_via("signup", "email", out["data"]["email_token"]), "google")
		other_app = quick_login.google(token(aud="someone-else.apps.googleusercontent.com"))
		self.assertEqual(other_app["error"]["code"], "GOOGLE_INVALID")
		forged = quick_login.google(token(OTHER_PRIVATE))
		self.assertEqual(forged["error"]["code"], "GOOGLE_INVALID")
		unverified = quick_login.google(token(email_verified=False))
		self.assertEqual(unverified["error"]["code"], "GOOGLE_UNVERIFIED")

	def test_limit_per_account_not_per_network(self):
		ident = f"limit-{frappe.generate_hash(length=8)}@example.com"
		for _ in range(3):
			quick_login.hit("test", ident, 3, force=True)
		with self.assertRaises(logic.QuickLoginError) as e:
			quick_login.hit("test", ident, 3, force=True)
		self.assertEqual(e.exception.code, "TOO_MANY_ATTEMPTS")
		quick_login.hit("test", "another-" + ident, 3, force=True)  # a classmate on the same network is fine
		self.assertGreaterEqual(quick_login.IP_LIMIT, 300)

	def _invite(self):
		tenant = frappe.get_doc({"doctype": "QTT Tenant", "tenant_name": "Google Join School", "slug": "google-join-school",
								 "owner_user": "Administrator", "status": "active"}).insert(ignore_permissions=True)
		frappe.get_doc({"doctype": "QTT Tenant Membership", "user": "Administrator", "tenant": tenant.name,
						"tenant_role": "Tenant Owner", "status": "active"}).insert(ignore_permissions=True)
		inv = api_invitation.invite_user(tenant.name, INVITEE, tenant_role="Member", product=_PRODUCT,
										 product_role="Manager")["invitation"]
		return tenant.name, frappe.db.get_value("QTT Invitation", inv, "token")

	def test_join_with_a_code_after_google(self):
		_tenant, code = self._invite()
		wrong = verify.issue_token("signup", "email", "someone@example.com", via="google")
		frappe.set_user("Guest")
		out = api_invitation.accept_invitation(code, full_name="Gita", email_token=wrong)
		self.assertEqual(out["error"]["code"], "EMAIL_NOT_VERIFIED")
		typed = verify.issue_token("signup", "email", INVITEE)  # a typed code, not Google: still needs a password
		out = api_invitation.accept_invitation(code, full_name="Gita", email_token=typed)
		self.assertEqual(out["error"]["code"], "EMAIL_NOT_VERIFIED")
		proof = verify.issue_token("signup", "email", INVITEE, via="google")
		with patch.object(frappe.local, "login_manager", MagicMock(), create=True) as lm:
			out = api_invitation.accept_invitation(code, full_name="Gita", email_token=proof)
		self.assertTrue(out["success"], out)
		self.assertTrue(out["data"]["signed_in"])
		lm.login_as.assert_called_once_with(INVITEE)
		self.assertIsNone(verify.token_via("signup", "email", proof))  # used up
		self.assertFalse(quick_login.has_password(INVITEE))
		from frappe.utils.password import update_password

		update_password(INVITEE, "A-real-Passw0rd!")  # Forgot password → set one
		self.assertTrue(quick_login.has_password(INVITEE))
		self.assertTrue(quick_login.has_password("Administrator"))

	def test_join_with_a_password_unchanged(self):
		_tenant, code = self._invite()
		out = api_invitation.accept_invitation(code, full_name="Gita", password="StrongPassword123!")
		self.assertTrue(out["success"], out)
		self.assertFalse(out["data"]["signed_in"])
		self.assertTrue(quick_login.has_password(INVITEE))
