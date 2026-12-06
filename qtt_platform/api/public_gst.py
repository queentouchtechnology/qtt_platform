"""
The free live GST number search on queentouchtech.in/gstin-checker/ (owner, 6 Dec 2026): a visitor types a GSTIN, the
page checks the format itself, then asks here for the government record — legal name, trade name, status, constitution
and date of registration. GST registrations are public records; nothing about a private person is looked up here.

Each search costs QTT money (verification.py, the same checks as Business › Profile), so it is guarded in layers:
  · the format and check character are checked first — a wrong number never reaches the service
  · a signed ticket from ticket() that must be 3 s – 2 h old (enquiry_rules), and a hidden trap field
  · Frappe rate limits per address, plus Desk › QTT Verification Settings › "Searches a day for each visitor"
  · "Most to spend on website searches a day" — when it's reached, searches stop for the day and the owner hears once
  · a number searched in the last 30 days is answered from the kept record, free, and doesn't count for the visitor
The service is never named in an answer.

  ticket   GET → {ticket}
  lookup   POST gstin, ticket, website (trap) → {result, gstin, legal_name, trade_name, status, constitution,
           registration_date, left, message}
           result: verified · inactive · not_found · invalid · limit · paused
"""

import frappe
from frappe.rate_limiter import rate_limit
from frappe.utils import today

from qtt_platform import enquiry_rules, verification
from qtt_platform import verification_rules as rules

SOURCE = "Website"


def _secret() -> str:
	from frappe.utils.password import get_encryption_key

	return "qtt-gst-search:" + get_encryption_key()


def _visitor_key() -> str:
	return f"qtt_gst_search:{today()}:{frappe.local.request_ip or 'unknown'}"


def _spent_today() -> int:
	"""Paise spent on website searches today (kept records cost nothing)."""
	return int(frappe.db.sql(f"select coalesce(sum(cost_paise), 0) from `tab{verification.CHECK}` where source = %s and test = 0 and creation >= %s",
							 (SOURCE, today()))[0][0] or 0)


@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=60, seconds=3600)
def ticket() -> dict:
	"""A signed ticket for the GST search on the website (valid 3 seconds to 2 hours after it's given)."""
	return {"ticket": enquiry_rules.make_ticket(_secret())}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=30, seconds=3600)
def lookup(gstin: str = "", ticket: str = "", website: str = "") -> dict:
	"""The government record of one GSTIN for the website's free GST search: legal and trade name, status, constitution,
	registration date, and how many searches the visitor has left today. Guarded by a ticket from ticket(), a trap field,
	limits per visitor and a daily spending limit (Desk › QTT Verification Settings › Website GST search)."""
	s = verification.settings()
	paused = {"result": "paused", "message": "Live search is resting for today. The format check above still works, and the GST portal has the record."}
	if website or enquiry_rules.check_ticket(ticket, _secret()):
		return paused  # a bot learns nothing
	try:
		g, _ = rules.clean("gstin", gstin)
	except rules.VerifyError as e:
		return {"result": "invalid", "message": str(e)}
	if not s.get("enabled") or not s.get("website_gst_search"):
		return paused
	per_day = int(s.get("website_per_visitor") or 0)
	key = _visitor_key()
	used = int(frappe.cache.get_value(key) or 0)
	kept = verification._cached(rules.fingerprint("gstin", g), bool(s.get("use_test_key")))
	if not kept:
		if used >= per_day:
			return {"result": "limit", "left": 0,
					"message": f"That's today's {per_day} free live searches from this connection. Sign up free in QTT OS to check every customer and supplier."}
		if _spent_today() + rules.COST["gstin"] > int(float(s.get("website_daily_limit") or 0) * 100):
			verification._tell_owner("The website's free GST search reached today's spending limit and stopped. Raise it in Desk › QTT Verification Settings if you want more.")
			return paused
	frappe.set_user("Administrator")  # the check record is written by the website, not a person
	try:
		r = verification.check("gstin", g, source=SOURCE, subject="queentouchtech.in/gstin-checker")
	except verification.VerificationUnavailable:
		return paused
	except Exception:
		# Never let an error (or its technical detail) reach the visitor: it would show how the search works behind
		frappe.db.rollback()
		frappe.log_error(title="Website GST search failed")
		return paused
	finally:
		frappe.set_user("Guest")
	if not r.get("cached"):
		used += 1
		frappe.cache.set_value(key, used, expires_in_sec=86400)
	d = r.get("details") or {}
	return {"result": r["result"], "gstin": g, "legal_name": r.get("record_name") or "", "trade_name": d.get("trade_name") or "",
			"status": d.get("status") or "", "constitution": d.get("constitution") or "", "registration_date": d.get("registration_date") or "",
			"left": max(0, per_day - used), "message": "" if r["result"] in ("verified", "inactive") else rules.summary("gstin", r["result"], "", {}, None, None, 0)}
