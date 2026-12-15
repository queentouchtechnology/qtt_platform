"""The invitation email names the site's product ({{ product }}) instead of always "QTT OS" (15 Dec 2026: a
QuizMaster Plus school's teacher invitation said QTT OS). emails.sync() never overwrites a template already in Desk,
so the stored one is replaced here — only while it is still the old wording (one rewritten in Desk is kept)."""

import frappe

from qtt_platform import email_rules

NAME = "QTT · Invitation"


def execute():
	if not frappe.db.exists("Email Template", NAME):
		return  # emails.sync() adds the new one after migrate
	t = frappe.get_doc("Email Template", NAME)
	if "{{ product }}" in (t.response_html or "") or "Or open the QTT OS app" not in (t.response_html or ""):
		return
	new = email_rules.parse_file(open(frappe.get_app_path("qtt_platform", "email_templates", "invitation.html"),
									  encoding="utf-8").read())
	t.subject, t.response_html, t.use_html = new["subject"], new["body"], 1
	t.save(ignore_permissions=True)
