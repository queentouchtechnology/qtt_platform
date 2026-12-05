"""
One-touch sign-in for the QTT app (rules in qtt_platform.quick_login_logic):

  google(id_token)                 Google account → signed in; an email with no
                                   account yet → {"status": "new"} plus a proof
                                   of the email, so signup only asks for the
                                   WhatsApp code
  enable_device(device_name, platform)   (signed in) trust this phone for
                                   fingerprint / Face ID → {device, secret}
  device_login(device, secret)     fingerprint / Face ID sign-in → new secret
  disable_device(device, secret?)  stop trusting a phone (signed in, or with its secret)

Switches: QTT App Settings → One-touch sign-in. Google uses the client ID of
Frappe's Social Login Key "google" (plus any extra IDs listed in settings).
Both sign-ins create an ordinary Frappe session (cookie), like a password login.

Limits (5 Dec 2026): a whole school often shares one public IP address, so the
per-IP limit is high (IP_LIMIT an hour) and the real limit is per Google account
(GOOGLE_PER_EMAIL) or per trusted phone (DEVICE_PER_DEVICE) → TOO_MANY_ATTEMPTS.
The Google ID token is checked here against Google's public keys (google-auth,
keys cached an hour); Google's tokeninfo is used only if google-auth is missing.
Accounts made through Google have a password nobody knows: has_password(user)
says so (the app offers "Set a password" through Forgot password instead).
"""

import hashlib
import time

import frappe
import requests
from frappe.rate_limiter import rate_limit

from qtt_platform import quick_login_logic as logic
from qtt_platform.errors import fail, ok

DEVICE = "QTT Trusted Device"
SETTINGS = "QTT App Settings"
TOKENINFO = "https://oauth2.googleapis.com/tokeninfo"
CERTS = "https://www.googleapis.com/oauth2/v1/certs"
IP_LIMIT = 600  # an hour, per IP address: a school's whole network
GOOGLE_PER_EMAIL = 20  # an hour, per Google account
DEVICE_PER_DEVICE = 30  # an hour, per trusted phone


def hit(scope: str, ident: str | None, limit: int, seconds: int = 3600, force: bool = False) -> None:
	"""Counts one try for (scope, ident); over `limit` in the window → TOO_MANY_ATTEMPTS. Only for real requests
	(like frappe's rate_limit), unless force (tests)."""
	if not ident or not (force or getattr(frappe, "request", None)):
		return
	key = frappe.cache.make_key(f"qtt_rl:{scope}:{hashlib.sha256(ident.strip().lower().encode()).hexdigest()[:24]}")
	n = frappe.cache.incrby(key, 1)
	if n == 1:
		frappe.cache.expire(key, seconds)
	if n > limit:
		raise logic.QuickLoginError("TOO_MANY_ATTEMPTS", "Too many sign-in attempts. Wait a few minutes and try again.")


def _google_certs(fresh: bool = False) -> dict:
	key = "qtt_google_oauth_certs"
	certs = None if fresh else frappe.cache.get_value(key)
	if not certs:
		r = requests.get(CERTS, timeout=10)
		r.raise_for_status()
		certs = r.json()
		frappe.cache.set_value(key, certs, expires_in_sec=3600)
	return certs


def verified_claims(id_token: str) -> dict:
	"""The token's claims once its signature, issue and expiry times are checked against Google's public keys. The
	audience / issuer / email checks stay in logic.check_google_claims. A bad token → {"error": ...}; an expired one
	→ GOOGLE_EXPIRED; Google not reachable → requests.RequestException."""
	try:
		from google.auth import jwt as google_jwt
	except ImportError:  # google-auth comes with Frappe; this is only a fallback
		r = requests.get(TOKENINFO, params={"id_token": id_token or ""}, timeout=10)
		claims = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
		return claims if r.status_code == 200 else {"error": claims.get("error") or r.status_code}
	for fresh in (False, True):  # Google rotates its keys: one retry with fresh keys
		try:
			return google_jwt.decode(id_token or "", certs=_google_certs(fresh), verify=True, audience=None,
									 clock_skew_in_seconds=10)
		except ValueError as e:
			msg = str(e).lower()
			if "expired" in msg:
				raise logic.QuickLoginError("GOOGLE_EXPIRED", "Google sign-in timed out. Please try again.") from None
			if "certificate for key id" in msg and not fresh:
				continue
			return {"error": "invalid_token"}
	return {"error": "invalid_token"}


_PASSWORD_PARENT = "__qtt_password_unknown"


def _auth_digest(user: str) -> str:
	row = frappe.db.sql("select `password` from `__Auth` where doctype='User' and name=%s and fieldname='password'", user)
	return hashlib.sha256(f"qtt:{row[0][0] if row else ''}".encode()).hexdigest()


def mark_password_unknown(user: str) -> None:
	"""The account got a random password nobody knows (made through Google). Remembered as a digest of the stored
	password hash, so the first real password set (Forgot password, Account) is noticed without any hook."""
	frappe.db.set_default(user, _auth_digest(user), parent=_PASSWORD_PARENT)


def has_password(user: str) -> bool:
	"""False only for an account made through Google whose password has never been set by the person."""
	marked = frappe.db.get_default(user, parent=_PASSWORD_PARENT)
	return not marked or marked != _auth_digest(user)


def _on(field: str) -> bool:
	value = frappe.get_cached_doc(SETTINGS).get(field)
	return True if value is None else bool(int(value))


def google_client_id() -> str | None:
	if not frappe.db.exists("Social Login Key", "google"):
		return None
	key = frappe.db.get_value("Social Login Key", "google", ["client_id", "enable_social_login"], as_dict=True)
	return key.client_id if key and key.enable_social_login and key.client_id else None


def login_rules() -> dict:
	"""For the app (get_app_config → "login")."""
	client = google_client_id()
	return {
		"google": bool(client) and _on("google_sign_in"),
		"google_client_id": client,
		"biometric": _on("biometric_sign_in"),
	}


def _sign_in(user: str) -> None:
	if not frappe.db.get_value("User", user, "enabled"):
		raise logic.QuickLoginError("USER_DISABLED", "This account is switched off. Contact your business admin.")
	frappe.local.login_manager.login_as(user)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=IP_LIMIT, seconds=3600)
def google(id_token: str) -> dict:
	try:
		if not login_rules()["google"]:
			raise logic.QuickLoginError("GOOGLE_OFF", "Google sign-in is switched off.")
		claims = verified_claims(id_token)
		allowed = logic.audiences(google_client_id(), frappe.get_cached_doc(SETTINGS).get("google_client_ids"))
		email, name = logic.check_google_claims(claims, allowed, time.time())
		hit("google", email, GOOGLE_PER_EMAIL)
		if frappe.db.exists("User", email):
			_sign_in(email)
			return ok({"status": "signed_in", "user": email})
		# New: Google has proven the email — signup skips the email code.
		from qtt_platform.api import verify

		return ok({"status": "new", "email": email, "full_name": name, "email_token": verify.issue_token("signup", "email", email, via="google")})
	except logic.QuickLoginError as e:
		return fail(e.code, str(e))
	except requests.RequestException:
		return fail("GOOGLE_UNREACHABLE", "Couldn't reach Google. Check your internet and try again.")


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=3600)
def enable_device(device_name: str | None = None, platform: str | None = None) -> dict:
	if not _on("biometric_sign_in"):
		return fail("BIOMETRIC_OFF", "Fingerprint and Face ID sign-in is switched off.")
	user = frappe.session.user
	secret = logic.new_secret()
	doc = frappe.get_doc({
		"doctype": DEVICE,
		"user": user,
		"device_name": (device_name or "")[:140],
		"platform": (platform or "")[:20],
		"secret_hash": logic.secret_hash(secret),
		"last_used_at": frappe.utils.now_datetime(),
	}).insert(ignore_permissions=True)
	# Keep the newest few per person.
	for old in frappe.get_all(DEVICE, filters={"user": user}, pluck="name", order_by="last_used_at desc")[logic.MAX_DEVICES_PER_USER:]:
		frappe.delete_doc(DEVICE, old, ignore_permissions=True, force=True)
	return ok({"device": doc.name, "secret": secret})


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=IP_LIMIT, seconds=3600)
def device_login(device: str, secret: str) -> dict:
	try:
		if not _on("biometric_sign_in"):
			raise logic.QuickLoginError("BIOMETRIC_OFF", "Fingerprint and Face ID sign-in is switched off.")
		hit("device", device, DEVICE_PER_DEVICE)
		row = frappe.db.get_value(DEVICE, device or "", ["name", "user", "secret_hash", "last_used_at"], as_dict=True) if device else None
		if not row or not logic.secret_matches(row.secret_hash, secret):
			raise logic.QuickLoginError("DEVICE_UNKNOWN", "Fingerprint sign-in has been turned off for this phone. Sign in with your password.")
		last = frappe.utils.get_datetime(row.last_used_at).timestamp() if row.last_used_at else None
		if logic.idle_too_long(last, time.time()):
			frappe.delete_doc(DEVICE, row.name, ignore_permissions=True, force=True)
			raise logic.QuickLoginError("DEVICE_EXPIRED", "It's been a while — sign in with your password once more.")
		new = logic.new_secret()
		frappe.db.set_value(DEVICE, row.name, {"secret_hash": logic.secret_hash(new), "last_used_at": frappe.utils.now_datetime()},
							update_modified=False)
		_sign_in(row.user)
		return ok({"user": row.user, "secret": new})
	except logic.QuickLoginError as e:
		return fail(e.code, str(e))


@frappe.whitelist(allow_guest=True, methods=["POST"])
def disable_device(device: str, secret: str | None = None) -> dict:
	row = frappe.db.get_value(DEVICE, device or "", ["name", "user", "secret_hash"], as_dict=True) if device else None
	if row and (row.user == frappe.session.user or logic.secret_matches(row.secret_hash, secret)):
		frappe.delete_doc(DEVICE, row.name, ignore_permissions=True, force=True)
	return ok({})


def prune_idle() -> None:
	cutoff = frappe.utils.add_days(frappe.utils.now_datetime(), -logic.DEVICE_IDLE_DAYS)
	frappe.db.delete(DEVICE, {"last_used_at": ["<", cutoff]})
