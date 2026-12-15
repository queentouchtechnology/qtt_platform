"""
Proving an email address or WhatsApp number with a one-time code — used by
self-service signup (api/saas.signup) so every new account has a real email
and a real WhatsApp number behind it.

  send_code(channel, target)         email → Frappe's outgoing mail (Brevo);
                                     whatsapp → QTT's WhatsApp number through
                                     Chatwoot, as the approved template set in
                                     QTT App Settings (default "reference_number")
  verify_code(channel, target, code) → {"token": ...} for signup to consume
  my_number / save_my_number         (signed in) the person's WhatsApp number, proven with a code here
                                     — signup no longer asks for it (owner, 23 Oct 2026): it's verified the
                                     first time it's needed (Home card, Account, WhatsApp features)

Which checks signup demands is set in QTT App Settings → Sign-up security.
Codes and tokens live only in Redis (short-lived); only an HMAC of a code is
stored. Rules (expiry, tries, resend wait) are in qtt_platform.otp_logic.

The WhatsApp sender comes from whichever app owns QTT's WhatsApp connection
(hook `qtt_whatsapp_sender`, today qtt_services.api.messaging.send_whatsapp),
so qtt_platform never names a product.
"""

import json
import time

import frappe
from frappe.rate_limiter import rate_limit

from qtt_platform import otp_logic as logic
from qtt_platform.errors import fail, ok

PURPOSES = ("signup", "file_link", "my_number")  # file_link: a guest proving their email to open a Files share link;
# my_number: a signed-in person proving their own WhatsApp number
SETTINGS = "QTT App Settings"

IP_LIMIT = 600  # an hour, per address, signed in: a whole school on one Wi-Fi
SEND_PER_PERSON = 10  # WhatsApp codes an hour one signed-in person may ask for, whatever the number
GUEST_SEND, GUEST_VERIFY = 12, 40  # an hour, per address, for people signing up


def _room(scope: str, guest_limit: int, person_limit: int | None = None) -> None:
	"""The limits under IP_LIMIT: guests per address (as before), signed-in people per person. Counted apart, so a class
	verifying its numbers never uses up the sign-up tries of the same network."""
	from qtt_platform.api.quick_login import hit
	from qtt_platform.quick_login_logic import QuickLoginError

	try:
		if frappe.session.user == "Guest":
			hit(f"{scope}_guest", getattr(frappe.local, "request_ip", None), guest_limit)
		elif person_limit:
			hit(scope, frappe.session.user, person_limit)
	except QuickLoginError:
		raise logic.OtpError("TOO_MANY", "Too many codes asked for. Try again in an hour.") from None


def _secret() -> str:
	from frappe.utils.password import get_encryption_key

	return get_encryption_key()


def _key(kind: str, purpose: str, channel: str, target: str) -> str:
	return f"qtt_otp:{kind}:{purpose}:{channel}:{target}"


def _load(key: str) -> dict | None:
	raw = frappe.cache.get_value(key)
	if not raw:
		return None
	return raw if isinstance(raw, dict) else json.loads(raw)


def _store(key: str, value: dict, ttl: int) -> None:
	frappe.cache.set_value(key, json.dumps(value), expires_in_sec=ttl)


def signup_rules() -> dict:
	"""What signup demands (QTT App Settings → Sign-up security); on unless switched off."""
	s = frappe.get_cached_doc(SETTINGS)

	def on(field):
		value = s.get(field)
		return True if value is None else bool(int(value))

	return {"verify_email": on("signup_verify_email"), "verify_whatsapp": on("signup_verify_whatsapp")}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=IP_LIMIT, seconds=3600)
def send_code(channel: str, target: str, purpose: str = "signup", name: str | None = None) -> dict:
	try:
		if purpose not in PURPOSES:
			raise logic.OtpError("INVALID_PURPOSE", "Unknown purpose.")
		if purpose == "my_number" and frappe.session.user == "Guest":
			raise logic.OtpError("INVALID_PURPOSE", "Sign in first.")
		_room("verify_send", GUEST_SEND, SEND_PER_PERSON)
		target = logic.normalize_target(channel, target)
		if purpose == "signup" and channel == "email" and frappe.db.exists("User", target):
			raise logic.OtpError("DUPLICATE_EMAIL", "An account with this email already exists. Sign in instead.")
		key = _key("code", purpose, channel, target)
		now = time.time()
		code, state = logic.issue(_secret(), purpose, channel, target, _load(key), now)
		_deliver(channel, target, code, name)
		_store(key, state, 3600)
		return ok({"sent_to": logic.mask(channel, target), "expires_in": logic.CODE_TTL, "resend_in": logic.RESEND_AFTER})
	except logic.OtpError as e:
		return fail(e.code, str(e).format(e.extra.get("wait", ""), e.extra.get("left", "")))
	except Exception:
		frappe.log_error(title=f"qtt verify: {channel} code not sent", message=frappe.get_traceback())
		where = "WhatsApp" if channel == "whatsapp" else "email"
		return fail("SEND_FAILED", f"We couldn't send the code by {where} just now. Please try again in a minute.")


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=IP_LIMIT, seconds=3600)
def verify_code(channel: str, target: str, code: str, purpose: str = "signup") -> dict:
	try:
		_room("verify_check", GUEST_VERIFY, GUEST_VERIFY)
		target = logic.normalize_target(channel, target)
		key = _key("code", purpose, channel, target)
		state = _load(key)
		try:
			state = logic.verify(_secret(), purpose, channel, target, code, state, time.time())
		except logic.OtpError as e:
			if "state" in e.extra:
				_store(key, e.extra["state"], 3600)
			raise
		_store(key, state, 3600)
		token = logic.new_token()
		_store(_key("token", purpose, channel, token), {"target": target}, logic.TOKEN_TTL)
		return ok({"token": token, "verified": target})
	except logic.OtpError as e:
		return fail(e.code, str(e).format(e.extra.get("left", "")))


def issue_token(purpose: str, channel: str, target: str, via: str | None = None) -> str:
	"""A proof for `target` obtained another way (via="google": Google has verified the email)."""
	token = logic.new_token()
	_store(_key("token", purpose, channel, token), {"target": logic.normalize_target(channel, target), "via": via}, logic.TOKEN_TTL)
	return token


def token_via(purpose: str, channel: str, token: str | None) -> str | None:
	"""How a proof was obtained: "google", or None (a code typed by the person)."""
	state = _load(_key("token", purpose, channel, token)) if token else None
	return (state or {}).get("via")


def check_token(purpose: str, channel: str, token: str | None, target: str) -> bool:
	"""True when `token` proves `target` (normalised) for this purpose."""
	if not token:
		return False
	state = _load(_key("token", purpose, channel, token))
	return bool(state) and state.get("target") == logic.normalize_target(channel, target)


def consume_token(purpose: str, channel: str, token: str | None) -> None:
	if token:
		frappe.cache.delete_value(_key("token", purpose, channel, token))


# ---------------------------------------------------------------- delivery


def _brand() -> str:
	"""The site's product (QuizMaster Plus on its site), else the company."""
	from qtt_platform.emails import brand_context

	b = brand_context()
	return b["brand"] if b["custom"] else "Queen Touch Technology"


def _deliver(channel: str, target: str, code: str, name: str | None) -> None:
	if channel == "email":
		brand = _brand()
		from qtt_platform import emails

		emails.send("QTT · Verification code", [target], {"code": code, "code_spaced": " ".join(code), "brand": brand,
															 "minutes": logic.CODE_TTL // 60, "preheader": f"{code} is your code"}, now=True)
		return
	senders = frappe.get_hooks("qtt_whatsapp_sender") or []
	if not senders:
		raise RuntimeError("No WhatsApp sender app is installed (hook qtt_whatsapp_sender).")
	s = frappe.get_cached_doc(SETTINGS)
	frappe.get_attr(senders[-1])(
		to=target,
		text=f"Your verification code is {code}",
		template=s.get("whatsapp_otp_template") or "reference_number",
		language=s.get("whatsapp_otp_language") or "en",
		params=[code],
		name=name,
		# What staff see in the Onbox conversation — never the code itself.
		display="Sign-up verification code sent (hidden).",
	)


# ---------------------------------------------------------------- the person's own WhatsApp number (after signup)


@frappe.whitelist(methods=["GET"])
def my_number() -> dict:
	"""The signed-in person's WhatsApp number: {phone (or null)}. Only a number proven with a code is kept."""
	return ok({"phone": frappe.db.get_value("User", frappe.session.user, "mobile_no") or None})


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=IP_LIMIT, seconds=3600)
def save_my_number(phone: str, token: str) -> dict:
	"""Keep the signed-in person's WhatsApp number once proven (send_code / verify_code, purpose "my_number"). Reports and
	alerts the business sends its owner on WhatsApp go here."""
	if frappe.session.user == "Guest":
		return fail("NOT_SIGNED_IN", "Sign in first.")
	if not check_token("my_number", "whatsapp", token, phone):
		return fail("PHONE_NOT_VERIFIED", "Please verify your WhatsApp number with the code we sent.")
	number = logic.normalize_target("whatsapp", phone)
	if frappe.db.get_value("User", {"mobile_no": number, "name": ["!=", frappe.session.user]}, "name"):
		# One number, one account (Frappe's own rule on User.mobile_no): brothers and sisters share a parent's phone
		return fail("NUMBER_IN_USE", "This number is already on another account. Use a different WhatsApp number.")
	frappe.db.set_value("User", frappe.session.user, "mobile_no", number, update_modified=False)
	consume_token("my_number", "whatsapp", token)
	return ok({"phone": number})
