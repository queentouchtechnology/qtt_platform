"""
The owner on WhatsApp (owner, 3 Dec 2026): each enquiry, internship application and form answer at once, and one daily
report of everything pending in QTT OS. Sent from QTT's WhatsApp with templates Meta already approved —
qtt_business_update ("Update for your business: {{1}} …") for alerts and qtt_report for the daily report — so nothing
new needs approval. Number and switches: Desk › QTT Ops Settings (Owner's WhatsApp, the two ticks, the hour).
Telegram alerts stay as they are; WhatsApp comes as well.

  alert(text)     one alert, queued (never slows the form that caused it); nothing without a number or with the tick off
  daily()         scheduler (hourly): the daily report at the owner's hour (India time), once a day
  daily_text()    what the report says — read it from the console to check before it goes
"""

import frappe
from frappe.utils import add_days, cint, get_url, getdate, now_datetime, today

SETTINGS = "QTT Ops Settings"
ALERT_TEMPLATE = "qtt_business_update"
REPORT_TEMPLATE = "qtt_report"
LIMIT = 950  # a template value is cut at 1,000 characters


def _settings():
	try:
		return frappe.get_cached_doc(SETTINGS)
	except Exception:
		return None


def _number() -> str:
	s = _settings()
	return ((s.get("owner_whatsapp") if s else "") or "").strip()


def alert(text: str) -> None:
	"""Each enquiry, internship application and house form answer, to the owner's WhatsApp."""
	s = _settings()
	if not s or not cint(s.get("whatsapp_alerts")) or not _number():
		return
	frappe.enqueue("qtt_platform.owner_alerts.send", queue="short", enqueue_after_commit=True, number=_number(),
				   text=str(text)[:LIMIT], template=ALERT_TEMPLATE)


def send(number: str, text: str, template: str) -> bool:
	if "qtt_services" not in frappe.get_installed_apps():
		return False
	try:
		from qtt_services.api.messaging import send_whatsapp

		send_whatsapp(number, text, template=template, name="QTT owner")
		return True
	except Exception:
		frappe.log_error(title=f"Owner WhatsApp ({template}) not sent")
		return False


# ---- the daily report ------------------------------------------------------------------------------------------------
def _count(doctype: str, filters) -> int:
	try:
		return frappe.db.count(doctype, filters) if frappe.db.exists("DocType", doctype) else 0
	except Exception:
		return 0


def _owners() -> list[str]:
	return [u for u in frappe.get_all("Has Role", filters={"role": "QTT Platform Owner", "parenttype": "User"}, pluck="parent", distinct=True)
			if u not in ("Administrator", "Guest")]


def _attention() -> list[dict]:
	try:
		from qtt_platform.api.admin_home import home_data

		return home_data().get("attention") or []
	except Exception:
		frappe.log_error(title="Owner daily report: QTT Admin attention not read")
		return []


def _tasks() -> tuple[list, int, int]:
	"""Open tasks given to the owner: (the first few, overdue, due today)."""
	rows = []
	for u in _owners():
		rows += frappe.get_all("Task", filters={"status": ["in", ["Open", "Working", "Pending Review", "Overdue"]], "_assign": ["like", f"%{u}%"]},
							   fields=["name", "subject", "exp_end_date"], order_by="exp_end_date asc", limit=50)
	seen, out = set(), []
	for r in rows:
		if r.name not in seen:
			seen.add(r.name)
			out.append(r)
	t = getdate(today())
	overdue = sum(1 for r in out if r.exp_end_date and getdate(r.exp_end_date) < t)
	due = sum(1 for r in out if r.exp_end_date and getdate(r.exp_end_date) == t)
	return out, overdue, due


def daily_text() -> str:
	"""Short on purpose (owner, 4 Dec 2026: the first one was hard to read): a WhatsApp template can't carry line breaks,
	so everything runs on as one paragraph — numbers first, the one or two most urgent things, then the link."""
	day = getdate(today())
	since = add_days(now_datetime(), -1)
	house = frappe.get_all("QTT Tenant", filters={"is_house": 1}, pluck="name") if frappe.get_meta("QTT Tenant").has_field("is_house") else []

	items = _attention()
	crit = sum(1 for i in items if i.get("level") == "critical")
	tasks, overdue, due = _tasks()
	counts = [
		(len(items), f"{len(items)} to check in QTT Admin" + (f" ({crit} urgent)" if crit else "")),
		(len(tasks), f"{len(tasks)} tasks" + (f" ({overdue} late)" if overdue else f" ({due} due today)" if due else "")),
		(n := _count("CRM Lead", {"source": "Website Form", "status": "New"}), f"{n} enquiries to answer"),
		(n := _count("QTT Internship Application", {"status": "New"}), f"{n} internship applications"),
		(n := _count("Managed Article", {"tenant": ["in", house or [""]], "status": "Draft"}), f"{n} articles to approve"),
		(n := _count("QTT Form Response", {"tenant": ["in", house or [""]], "submitted_at": [">", since]}), f"{n} new form answers"),
		(n := _count("Error Log", {"creation": [">", since]}), f"{n} server errors"),
	]
	parts = [text for n, text in counts if n]
	if not parts:
		return f"{day.strftime('%d %b')}: nothing waiting today. {get_url('/app')}"
	urgent = [i for i in items if i.get("level") == "critical"] or items
	first = "; ".join(f"{(i.get('title') or '')[:40]}" for i in urgent[:2] if i.get("title"))
	text = f"{day.strftime('%d %b')}: " + ", ".join(parts) + "." + (f" First: {first}." if first else "") + f" Open {get_url('/app')}"
	return text if len(text) <= LIMIT else text[:LIMIT - 1] + "…"


def daily() -> None:
	"""Hourly: at the owner's hour (India time), once a day."""
	s = _settings()
	if not s or not cint(s.get("daily_whatsapp")) or not _number():
		return
	now = now_datetime()  # the site's time zone (Asia/Kolkata)
	if now.hour != cint(s.get("daily_whatsapp_hour") or 9):
		return
	last = s.get("last_daily_whatsapp")
	if last and getdate(last) == getdate(now):
		return
	frappe.db.set_single_value(SETTINGS, "last_daily_whatsapp", now)  # first: a failure never sends twice in the hour
	frappe.db.commit()
	send(_number(), daily_text(), REPORT_TEMPLATE)
