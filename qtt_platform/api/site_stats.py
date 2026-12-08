"""
QTT's own count of queentouchtech.in visits (owner, 8 Dec 2026) — Google Analytics only sees the few visitors who tap
Accept, so the website also sends every page view and tool use here. Anonymous by construction:
  · no cookies and nothing kept on the visitor's device
  · no IP address or browser string is stored: a visitor is a 16-character code made from them with a secret that
    changes every day, so the same person can't be followed from one day to the next
  · only the page, the site that sent them (its name only), phone / tablet / computer, and for tool uses the tool and
    a few plain words (e.g. "kind=upi") — never what anyone typed
Switch and how long visits are kept: Desk › QTT Ops Settings › Website visits. Bots are left out.

  hit      POST (guest, from website/static/site.js): p (path), r (referring site), u (utm_source), w (screen width),
           e (tool use name, optional), d (its few words) → {}
  visits   GET (QTT Platform Owners; QTT Admin › Reports › Website visits): days (1–366) → totals, days, pages,
           sources, devices, tools — with the period before for comparison
  purge    daily (hooks): visits older than the keep-for days
"""

import hashlib
import re

import frappe
from frappe.rate_limiter import rate_limit
from frappe.utils import add_days, add_to_date, getdate, now_datetime, today

from qtt_platform.tenant.guards import require_platform_owner

DOCTYPE = "QTT Site Hit"
_BOT = re.compile(r"bot|crawl|spider|slurp|headless|lighthouse|preview|facebookexternalhit|python|curl|wget|httpclient|monitor|pingdom|uptime", re.I)
_PATH = re.compile(r"^/[\w\-./~%]{0,139}$")
_EVENT = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
_SOURCES = (  # referring site → a plain name
	(r"(^|\.)google\.", "Google"), (r"(^|\.)bing\.com$", "Bing"), (r"(^|\.)duckduckgo\.com$", "DuckDuckGo"), (r"(^|\.)yahoo\.", "Yahoo"),
	(r"(^|\.)(facebook\.com|fb\.com|fb\.me)$", "Facebook"), (r"(^|\.)instagram\.com$", "Instagram"), (r"(^|\.)(t\.co|x\.com|twitter\.com)$", "X"),
	(r"(^|\.)linkedin\.com$|^lnkd\.in$", "LinkedIn"), (r"(^|\.)(whatsapp\.com|wa\.me)$", "WhatsApp"), (r"(^|\.)youtube\.com$", "YouTube"),
	(r"(^|\.)(chatgpt\.com|openai\.com)$", "ChatGPT"), (r"(^|\.)perplexity\.ai$", "Perplexity"), (r"(^|\.)(queentouchtech\.com)$", "queentouchtech.com"),
)


def _settings() -> dict:
	return frappe.db.get_value("QTT Ops Settings", None, ["count_site_visits", "site_visits_keep_days"], as_dict=True) or {}


def _source(ref: str, utm: str) -> str:
	utm = re.sub(r"[^\w .-]", "", (utm or "").strip())[:40]
	if utm:
		return utm.lower()
	host = re.sub(r"^www\.", "", (ref or "").strip().lower())[:80]
	if not host or not re.fullmatch(r"[a-z0-9.-]+", host) or host.endswith("queentouchtech.in"):
		return "direct"
	for pattern, name in _SOURCES:
		if re.search(pattern, host):
			return name
	return host


def _device(width) -> str:
	try:
		w = int(float(width))
	except (TypeError, ValueError):
		return "computer"
	return "phone" if w < 600 else "tablet" if w < 1024 else "computer"


def _visitor(day: str) -> str:
	from frappe.utils.password import get_encryption_key

	ip = frappe.local.request_ip or ""
	ua = (frappe.get_request_header("User-Agent") or "")[:300]
	return hashlib.sha256(f"qtt-site:{get_encryption_key()}:{day}:{ip}:{ua}".encode()).hexdigest()[:16]


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=300, seconds=3600)
def hit(p: str = "", r: str = "", u: str = "", w=None, e: str = "", d: str = "") -> dict:
	"""One page view (no e) or tool use (e) from queentouchtech.in — anonymous; see the top of this file."""
	try:
		ua = frappe.get_request_header("User-Agent") or ""
		path = (p or "").split("?")[0].split("#")[0][:140]
		if not ua or _BOT.search(ua) or not _PATH.match(path) or not _settings().get("count_site_visits"):
			return {}
		event = (e or "").strip()
		if event and not _EVENT.match(event):
			return {}
		day = today()
		visitor = _visitor(day)
		first = 0 if event or frappe.db.exists(DOCTYPE, {"day": day, "visitor": visitor, "kind": "view"}) else 1
		frappe.get_doc({
			"doctype": DOCTYPE, "at": now_datetime(), "day": day, "kind": "event" if event else "view", "path": path,
			"event": event or None, "detail": re.sub(r"[^\w.=,:\- ]", "", d or "")[:60] or None,
			"source": _source(r, u) if not event else None, "device": _device(w), "visitor": visitor, "first_view": first,
		}).db_insert()
		frappe.db.commit()
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="Website visit count failed")
	return {}


@frappe.whitelist(methods=["GET"])
def visits(days: int = 7) -> dict:
	"""QTT Admin › Reports › Website visits: the last `days` days (today included) and the same length before."""
	require_platform_owner()
	n = max(1, min(366, int(days or 7)))
	end = getdate(today())
	start = add_days(end, -(n - 1))
	pstart, pend = add_days(start, -n), add_days(start, -1)

	def totals(s, e) -> dict:
		r = frappe.db.sql(f"""SELECT COUNT(DISTINCT CONCAT(day, visitor)) visitors, SUM(kind = 'view') views, SUM(kind = 'event') uses
			FROM `tab{DOCTYPE}` WHERE day BETWEEN %s AND %s""", (s, e), as_dict=True)[0]
		return {"visitors": int(r.visitors or 0), "views": int(r.views or 0), "tool_uses": int(r.uses or 0)}

	q = lambda sql: frappe.db.sql(sql, (start, end), as_dict=True)  # noqa: E731
	per_day = {str(x.day): x for x in q(f"""SELECT day, COUNT(DISTINCT visitor) visitors, SUM(kind = 'view') views
		FROM `tab{DOCTYPE}` WHERE day BETWEEN %s AND %s GROUP BY day""")}
	return {
		"days": n, "start": str(start), "end": str(end),
		"totals": totals(start, end), "before": totals(pstart, pend),
		"now": int(frappe.db.sql(f"SELECT COUNT(DISTINCT visitor) FROM `tab{DOCTYPE}` WHERE at >= %s", (add_to_date(now_datetime(), minutes=-30),))[0][0] or 0),
		"per_day": [{"day": str(add_days(start, i)), "visitors": int((per_day.get(str(add_days(start, i))) or {}).get("visitors") or 0),
					 "views": int((per_day.get(str(add_days(start, i))) or {}).get("views") or 0)} for i in range(n)],
		"pages": [dict(x) for x in q(f"""SELECT path, SUM(kind = 'view') views, COUNT(DISTINCT CONCAT(day, visitor)) visitors
			FROM `tab{DOCTYPE}` WHERE day BETWEEN %s AND %s AND kind = 'view' GROUP BY path ORDER BY views DESC LIMIT 25""")],
		"sources": [dict(x) for x in q(f"""SELECT source, COUNT(*) visitors FROM `tab{DOCTYPE}`
			WHERE day BETWEEN %s AND %s AND first_view = 1 GROUP BY source ORDER BY visitors DESC LIMIT 12""")],
		"devices": [dict(x) for x in q(f"""SELECT device, COUNT(*) visitors FROM `tab{DOCTYPE}`
			WHERE day BETWEEN %s AND %s AND first_view = 1 GROUP BY device ORDER BY visitors DESC""")],
		"tools": [dict(x) for x in q(f"""SELECT event, path, COUNT(*) uses, COUNT(DISTINCT CONCAT(day, visitor)) visitors FROM `tab{DOCTYPE}`
			WHERE day BETWEEN %s AND %s AND kind = 'event' GROUP BY event, path ORDER BY uses DESC LIMIT 25""")],
		# new businesses by the website page that sent them (?from= on the site's app links → saas.signup)
		"signups": [dict(x) for x in frappe.db.sql("""SELECT signup_from path, COUNT(*) businesses FROM `tabQTT Tenant`
			WHERE IFNULL(signup_from, '') != '' AND DATE(creation) BETWEEN %s AND %s GROUP BY signup_from ORDER BY businesses DESC LIMIT 25""",
			(start, end), as_dict=True)],
	}


def month_totals(start, end) -> dict:
	"""For QTT Admin › Reports (monthly): visitors, page views and tool uses in a month."""
	r = frappe.db.sql(f"""SELECT COUNT(DISTINCT CONCAT(day, visitor)) visitors, SUM(kind = 'view') views, SUM(kind = 'event') uses
		FROM `tab{DOCTYPE}` WHERE day BETWEEN %s AND %s""", (start, end), as_dict=True)[0]
	return {"visitors": int(r.visitors or 0), "views": int(r.views or 0), "tool_uses": int(r.uses or 0)}


def purge() -> None:
	"""Daily: visits older than QTT Ops Settings › Keep visits for (days)."""
	keep = int(_settings().get("site_visits_keep_days") or 400)
	frappe.db.delete(DOCTYPE, {"day": ["<", add_days(today(), -keep)]})
	frappe.db.commit()
