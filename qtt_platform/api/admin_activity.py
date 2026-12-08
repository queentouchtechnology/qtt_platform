"""
QTT Admin › Activity (owner, 8 Dec 2026): who uses QTT, and what they do — website visitors and app users on one screen.
QTT Platform Owners only; read-only.

  Website (QTT Site Hit — site_stats.py): visitors are anonymous; one row = one visitor on one day (their daily code),
  with where they came from, device, pages and tool uses; their visit is the pages and tools in order.
  App (QTT App Event — analytics.py; only people who share usage data): one row = one person, with their business(es),
  last active, actions and sessions; their actions are the screens and events in order.

  overview(days)                         both sides' totals and day by day
  website_visitors(days, start, size)    visitor-days, newest first
  website_visit(day, visitor)            that visit's pages and tool uses in order
  app_people(days, q, start, size)       people, most recently active first
  app_person(user, days, start, size)    that person's actions, newest first
"""

import frappe
from frappe.utils import add_days, getdate, today

from qtt_platform import app_areas
from qtt_platform.tenant.guards import require_platform_owner

SITE, APP = "QTT Site Hit", "QTT App Event"


def _range(days) -> tuple:
	n = max(1, min(366, int(days or 7)))
	end = getdate(today())
	return n, add_days(end, -(n - 1)), end


def _page(start, size) -> tuple[int, int]:
	return max(0, int(start or 0)), max(1, min(100, int(size or 20)))


@frappe.whitelist(methods=["GET"])
def overview(days: int = 7) -> dict:
	"""Website visitors / views / tool uses and app people / businesses / actions over the last `days` days, day by day."""
	require_platform_owner()
	n, s, e = _range(days)
	es, ee = f"{s} 00:00:00", f"{e} 23:59:59"
	w = frappe.db.sql(f"""SELECT COUNT(DISTINCT CONCAT(day, visitor)) visitors, SUM(kind='view') views, SUM(kind='event') uses
		FROM `tab{SITE}` WHERE day BETWEEN %s AND %s""", (s, e), as_dict=True)[0]
	a = frappe.db.sql(f"""SELECT COUNT(DISTINCT user) people, COUNT(DISTINCT tenant) businesses, COUNT(*) actions,
		COUNT(DISTINCT session_id) sessions FROM `tab{APP}` WHERE occurred_at BETWEEN %s AND %s""", (es, ee), as_dict=True)[0]
	wd = {str(r.day): int(r.v or 0) for r in frappe.db.sql(f"SELECT day, COUNT(DISTINCT visitor) v FROM `tab{SITE}` WHERE day BETWEEN %s AND %s GROUP BY day", (s, e), as_dict=True)}
	ad = {str(r.d): int(r.v or 0) for r in frappe.db.sql(f"SELECT DATE(occurred_at) d, COUNT(DISTINCT user) v FROM `tab{APP}` WHERE occurred_at BETWEEN %s AND %s GROUP BY d", (es, ee), as_dict=True)}
	days_list = [str(add_days(s, i)) for i in range(n)]
	return {
		"days": n, "start": str(s), "end": str(e),
		"website": {"visitors": int(w.visitors or 0), "views": int(w.views or 0), "tool_uses": int(w.uses or 0), "per_day": [wd.get(d, 0) for d in days_list]},
		"app": {"people": int(a.people or 0), "businesses": int(a.businesses or 0), "actions": int(a.actions or 0), "sessions": int(a.sessions or 0),
				"per_day": [ad.get(d, 0) for d in days_list]},
		"day_list": days_list,
	}


@frappe.whitelist(methods=["GET"])
def website_visitors(days: int = 7, start: int = 0, size: int = 20) -> dict:
	"""One row per visitor per day, newest first: day, visitor code, came from, device, first page, pages, tool uses, times."""
	require_platform_owner()
	_, s, e = _range(days)
	st, sz = _page(start, size)
	rows = frappe.db.sql(f"""SELECT day, visitor, MIN(at) first_at, MAX(at) last_at, SUM(kind='view') views, SUM(kind='event') uses,
			MAX(CASE WHEN first_view = 1 THEN source END) source, MAX(device) device,
			SUBSTRING_INDEX(GROUP_CONCAT(CASE WHEN kind='view' THEN path END ORDER BY at SEPARATOR '\\n'), '\\n', 1) entry,
			GROUP_CONCAT(DISTINCT CASE WHEN kind='event' THEN event END SEPARATOR ',') tools
		FROM `tab{SITE}` WHERE day BETWEEN %s AND %s GROUP BY day, visitor ORDER BY last_at DESC LIMIT %s OFFSET %s""", (s, e, sz + 1, st), as_dict=True)
	out = [{"day": str(r.day), "visitor": r.visitor, "first_at": str(r.first_at), "last_at": str(r.last_at), "views": int(r.views or 0),
			"uses": int(r.uses or 0), "source": r.source or "direct", "device": r.device or "", "entry": r.entry or "",
			"tools": [t for t in (r.tools or "").split(",") if t]} for r in rows[:sz]]
	return {"rows": out, "more": len(rows) > sz}


@frappe.whitelist(methods=["GET"])
def website_visit(day: str, visitor: str) -> dict:
	"""That visitor's pages and tool uses on that day, in order."""
	require_platform_owner()
	rows = frappe.db.sql(f"""SELECT at, kind, path, event, detail, source, device FROM `tab{SITE}` WHERE day = %s AND visitor = %s ORDER BY at""",
						 (getdate(day), (visitor or "")[:16]), as_dict=True)
	return {"steps": [{"at": str(r.at), "kind": r.kind, "path": r.path, "event": r.event or "", "detail": r.detail or "",
					   "source": r.source or "", "device": r.device or ""} for r in rows[:500]]}


@frappe.whitelist(methods=["GET"])
def app_people(days: int = 7, q: str = "", start: int = 0, size: int = 20) -> dict:
	"""People who used the app in the last `days` days, most recently active first: name, email, businesses, last active,
	actions, sessions, platform, the app area they used most."""
	require_platform_owner()
	_, s, e = _range(days)
	st, sz = _page(start, size)
	cond, args = "", [f"{s} 00:00:00", f"{e} 23:59:59"]
	if q and q.strip():
		cond = " AND (ev.user LIKE %s OR u.full_name LIKE %s OR t.tenant_name LIKE %s)"
		like = f"%{q.strip()[:60]}%"
		args += [like, like, like]
	rows = frappe.db.sql(f"""SELECT ev.user, u.full_name, MAX(ev.occurred_at) last_at, COUNT(*) actions, COUNT(DISTINCT ev.session_id) sessions,
			GROUP_CONCAT(DISTINCT t.tenant_name ORDER BY t.tenant_name SEPARATOR ', ') businesses,
			SUBSTRING_INDEX(GROUP_CONCAT(ev.platform ORDER BY ev.occurred_at DESC SEPARATOR ','), ',', 1) platform
		FROM `tab{APP}` ev LEFT JOIN `tabUser` u ON u.name = ev.user LEFT JOIN `tabQTT Tenant` t ON t.name = ev.tenant
		WHERE ev.occurred_at BETWEEN %s AND %s{cond} GROUP BY ev.user, u.full_name ORDER BY last_at DESC LIMIT %s OFFSET %s""",
						 (*args, sz + 1, st), as_dict=True)
	areas = {}
	if rows:
		for r in frappe.db.sql(f"""SELECT user, COALESCE(area, '') a, COUNT(*) n FROM `tab{APP}` WHERE occurred_at BETWEEN %s AND %s
				AND user IN %s GROUP BY user, a""", (args[0], args[1], tuple(r.user for r in rows[:sz])), as_dict=True):
			if r.a and r.a not in ("os",) and r.n > areas.get(r.user, ("", 0))[1]:
				areas[r.user] = (r.a, r.n)
	out = [{"user": r.user, "name": r.full_name or r.user, "businesses": r.businesses or "", "last_at": str(r.last_at), "actions": int(r.actions or 0),
			"sessions": int(r.sessions or 0), "platform": r.platform or "", "top_area": app_areas.LABELS.get(areas.get(r.user, ("", 0))[0], "")} for r in rows[:sz]]
	return {"rows": out, "more": len(rows) > sz}


@frappe.whitelist(methods=["GET"])
def app_person(user: str, days: int = 30, start: int = 0, size: int = 50) -> dict:
	"""That person's actions in the app, newest first: when, what (event and screen), which app area, business, device."""
	require_platform_owner()
	_, s, e = _range(days)
	st, sz = _page(start, size)
	rows = frappe.db.sql(f"""SELECT ev.occurred_at, ev.event, ev.screen, ev.product, ev.area, ev.platform, ev.app_version, t.tenant_name
		FROM `tab{APP}` ev LEFT JOIN `tabQTT Tenant` t ON t.name = ev.tenant
		WHERE ev.user = %s AND ev.occurred_at BETWEEN %s AND %s ORDER BY ev.occurred_at DESC LIMIT %s OFFSET %s""",
						 (user, f"{s} 00:00:00", f"{e} 23:59:59", sz + 1, st), as_dict=True)
	out = [{"at": str(r.occurred_at), "event": r.event, "screen": r.screen or "", "area": app_areas.LABELS.get(r.area or "", r.area or r.product or ""),
			"business": r.tenant_name or "", "platform": r.platform or "", "version": r.app_version or ""} for r in rows[:sz]]
	return {"rows": out, "more": len(rows) > sz}
