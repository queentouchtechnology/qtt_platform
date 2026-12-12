"""
Daily Telegram reminder for a Project (owner, 12 Dec 2026: "to-do list ... in a project task, inform me through
Telegram daily until I stop it from that project").

Desk › Project: tick **Daily Telegram reminder** (and the hour, India time). Every day at that hour the owner's private
Telegram (QTT Ops Settings › Owner's private Telegram chat, the ops bot) gets the project's open tasks: what, priority,
due date, late ones first. Stop: untick it, or set the project to Completed / Cancelled. When every task is closed the
last message says so and the tick turns itself off.

  ensure_fields()   after_migrate: the three Custom Fields on Project
  hourly()          scheduler: sends for each ticked project at its hour, once a day
  send_now(project) Desk / console: send one now (System Manager)
"""

import frappe
from frappe.utils import cint, get_url, getdate, now_datetime, today

OPEN = ("Open", "Working", "Pending Review", "Overdue")
PRIORITY = {"Urgent": 0, "High": 1, "Medium": 2, "Low": 3}
LIMIT = 4000  # Telegram allows 4,096 characters
# On every reminder (owner, 12 Dec 2026): how to use it, so nobody has to remember.
FOOTER = """ℹ️ How this works (Desk › Project):
• Sent daily at {hour}:00 India time. Change: “Reminder hour” (0–23).
• Done a task? Set it to Completed or Cancelled; it leaves the next message.
• Stop: untick “Daily Telegram reminder”, or set the project to Completed / Cancelled.
• All tasks closed: one last “all done” message, then it stops by itself.
• Any other project: tick the same box to get its daily list too."""


def ensure_fields() -> None:
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	if not frappe.db.exists("DocType", "Project"):
		return
	create_custom_fields({"Project": [
		{"fieldname": "telegram_daily", "label": "Daily Telegram reminder", "fieldtype": "Check", "insert_after": "status",
		 "description": "Every day the open tasks go to the owner's private Telegram. Untick to stop."},
		{"fieldname": "telegram_hour", "label": "Reminder hour (India time, 0-23)", "fieldtype": "Int", "default": "9",
		 "insert_after": "telegram_daily", "depends_on": "telegram_daily"},
		{"fieldname": "telegram_last_sent", "label": "Last Telegram reminder", "fieldtype": "Date", "read_only": 1,
		 "no_copy": 1, "insert_after": "telegram_hour", "depends_on": "telegram_daily"},
	]}, update=True)


def _tasks(project: str) -> list:
	rows = frappe.get_all("Task", filters={"project": project, "status": ["in", OPEN]},
						  fields=["name", "subject", "priority", "exp_end_date", "status"], limit=200)
	t = getdate(today())

	def key(r):
		late = 0 if r.exp_end_date and getdate(r.exp_end_date) < t else 1
		return (late, PRIORITY.get(r.priority, 2), str(r.exp_end_date or "9999"), r.subject or "")

	return sorted(rows, key=key)


def message(project: str) -> tuple[str, int]:
	p = frappe.get_doc("Project", project)
	rows = _tasks(project)
	t = getdate(today())
	link = get_url(f"/app/project/{project}")
	if not rows:
		return f"✅ {p.project_name}: every task is done. Reminders stop now.\n{link}", 0
	late = sum(1 for r in rows if r.exp_end_date and getdate(r.exp_end_date) < t)
	head = f"📋 {p.project_name} — {len(rows)} open" + (f", {late} late" if late else "") + f" ({t.strftime('%d %b')})"
	lines = [head, ""]
	for i, r in enumerate(rows, 1):
		due = ""
		if r.exp_end_date:
			d = getdate(r.exp_end_date)
			due = " · ⚠️ late since " + d.strftime("%d %b") if d < t else " · due today" if d == t else " · due " + d.strftime("%d %b")
		flag = "🔴 " if r.priority == "Urgent" else "🟠 " if r.priority == "High" else ""
		lines.append(f"{i}. {flag}{r.subject}{due}")
	hour = cint(p.get("telegram_hour")) if p.get("telegram_hour") is not None else 9
	tail = "\n".join(["", "", f"Details: {link}", "", FOOTER.format(hour=hour)])
	body = "\n".join(lines)
	if len(body) + len(tail) > LIMIT:  # a long list is cut, the footer always stays
		body = body[:LIMIT - len(tail) - 1] + "…"
	return body + tail, len(rows)


def _send(text: str) -> bool:
	from qtt_platform.api.enquiry import owner_telegram_chat

	chat = owner_telegram_chat()
	token = frappe.get_cached_doc("QTT Ops Settings").get_password("telegram_bot_token", raise_exception=False)
	if not chat or not token:
		return False
	import requests

	r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
					  data={"chat_id": chat, "text": text, "disable_web_page_preview": "true"}, timeout=15)
	return r.ok


def _remind(project: str) -> bool:
	text, n = message(project)
	frappe.db.set_value("Project", project, "telegram_last_sent", today(), update_modified=False)
	if not n:
		frappe.db.set_value("Project", project, "telegram_daily", 0, update_modified=False)
	frappe.db.commit()  # first: a failure never sends twice in the hour
	try:
		return _send(text)
	except Exception:
		frappe.log_error(title=f"Project Telegram reminder not sent: {project}")
		return False


def hourly() -> None:
	if not frappe.get_meta("Project").has_field("telegram_daily"):
		return
	now = now_datetime()  # the site's time zone (Asia/Kolkata)
	for p in frappe.get_all("Project", filters={"telegram_daily": 1, "status": ["not in", ["Completed", "Cancelled"]]},
							fields=["name", "telegram_hour", "telegram_last_sent"]):
		hour = cint(p.telegram_hour) if p.telegram_hour is not None else 9
		if now.hour != hour or (p.telegram_last_sent and getdate(p.telegram_last_sent) == getdate(now)):
			continue
		_remind(p.name)


@frappe.whitelist()
def send_now(project: str) -> bool:
	"""Send a project's open-task reminder to the owner's Telegram now (System Manager)."""
	frappe.only_for("System Manager")
	return _send(message(project)[0])
