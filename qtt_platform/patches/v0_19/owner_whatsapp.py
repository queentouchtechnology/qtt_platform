"""The owner's WhatsApp for alerts and the daily pending report (owner, 3 Dec 2026) — Desk › QTT Ops Settings.
Only fills an empty number, so a number changed in Desk stays."""

import frappe


def execute():
	frappe.reload_doc("qtt_platform", "doctype", "qtt_ops_settings")
	if not (frappe.db.get_single_value("QTT Ops Settings", "owner_whatsapp") or "").strip():
		frappe.db.set_single_value("QTT Ops Settings", "owner_whatsapp", "+91 94872 00764")
	for field, value in (("whatsapp_alerts", 1), ("daily_whatsapp", 1), ("daily_whatsapp_hour", 9)):
		if frappe.db.get_single_value("QTT Ops Settings", field) in (None, ""):
			frappe.db.set_single_value("QTT Ops Settings", field, value)
