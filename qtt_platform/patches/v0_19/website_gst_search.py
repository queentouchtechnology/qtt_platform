"""The website's free GST search (owner, 6 Dec 2026) — Desk › QTT Verification Settings › Website GST search: on,
5 live searches a day for each visitor, at most ₹100 a day. New fields on a settings page start empty (an empty
spending limit would mean ₹0), so the first time they are set here; values changed in Desk later stay."""

import frappe

S = "QTT Verification Settings"


def execute():
	frappe.reload_doc("qtt_platform", "doctype", "qtt_verification_settings")
	frappe.reload_doc("qtt_platform", "doctype", "qtt_verification_check")
	have = frappe.db.sql("select field from tabSingles where doctype = %s and field in ('website_gst_search', 'website_per_visitor', 'website_daily_limit')", S)
	if have:
		return
	for field, value in (("website_gst_search", 1), ("website_per_visitor", 5), ("website_daily_limit", 100)):
		frappe.db.set_single_value(S, field, value)
