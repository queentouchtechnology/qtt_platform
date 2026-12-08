"""QTT's own anonymous count of website visits (owner, 8 Dec 2026) — Desk › QTT Ops Settings › Website visits: on, kept
400 days. New fields on a settings page start empty (off), so the first time they are set here; Desk changes stay."""

import frappe

S = "QTT Ops Settings"


def execute():
	frappe.reload_doc("qtt_platform", "doctype", "qtt_ops_settings")
	frappe.reload_doc("qtt_platform", "doctype", "qtt_site_hit")
	if frappe.db.sql("select field from tabSingles where doctype = %s and field in ('count_site_visits', 'site_visits_keep_days')", S):
		return
	frappe.db.set_single_value(S, "count_site_visits", 1)
	frappe.db.set_single_value(S, "site_visits_keep_days", 400)
