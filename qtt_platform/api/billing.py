"""
Tenant-facing billing endpoints, plus the inbound webhook handler.

The webhook function is deliberately the only `allow_guest=True`
whitelisted method in this entire app — everything else requires a real
Frappe session. A payment gateway's server calls it with no session at
all; the ONLY authentication is the signature check inside
billing.service.process_webhook(), which runs before a single payload
field is read (hardening review section 10).
"""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from qtt_platform.billing import service as billing_service
from qtt_platform.errors import QttApiError, fail, ok
from qtt_platform.subscription import service as subscription_service
from qtt_platform.tenant.context import resolve_active_tenant
from qtt_platform.tenant.guards import require_tenant_membership, require_tenant_role

_BILLING_MANAGER_ROLES = ["Tenant Owner"]
PAYMENTS_OFF = "Payments aren't available right now. Please try again later."


@frappe.whitelist()
def get_my_invoices(tenant: str) -> list[dict]:
	"""Read-only — any active tenant member may see the tenant's own
	invoices, not only Tenant Owner/Admin (matches get_my_subscription's
	same reasoning in api/subscription.py)."""
	require_tenant_membership(tenant)
	rows = frappe.get_all(
		"QTT Invoice",
		filters={"tenant": tenant},
		fields=["name", "amount", "currency", "status", "due_date", "creation"],
		order_by="creation desc",
	)
	return rows


@frappe.whitelist()
def get_my_payments(tenant: str) -> list[dict]:
	"""SaaS lifecycle Phase H (dashboard "payments" section). Read-only,
	same any-active-member visibility as get_my_invoices() above — QTT
	Payment has no `tenant` field of its own (append-only, gateway-
	neutral, per Phase C/D's immutability design), so this joins through
	QTT Invoice.tenant rather than adding one; a payment's tenant is
	always its invoice's tenant, never independently meaningful."""
	require_tenant_membership(tenant)
	invoice_names = frappe.get_all("QTT Invoice", filters={"tenant": tenant}, pluck="name")
	if not invoice_names:
		return []
	return frappe.get_all(
		"QTT Payment",
		filters={"invoice": ["in", invoice_names]},
		fields=["name", "invoice", "amount", "currency", "status", "paid_at", "refund_of"],
		order_by="paid_at desc",
	)


@frappe.whitelist()
def create_payment_order(tenant: str, invoice: str, *, gateway_key: str = "razorpay") -> dict:
	require_tenant_role(tenant, _BILLING_MANAGER_ROLES)

	invoice_tenant = frappe.db.get_value("QTT Invoice", invoice, "tenant")
	if invoice_tenant != tenant:
		frappe.throw(_("This invoice belongs to another business."), frappe.PermissionError)

	if not billing_service.payments_ready(gateway_key):  # never the raw "not configured" text (billing doc 7)
		frappe.log_error(title="Payment gateway not ready",
						 message=f"QTT Payment Gateway Config › {gateway_key} is off, or its key or secret is missing or can't be read.")
		frappe.local.response["error_code"] = "PAYMENT_NOT_AVAILABLE"
		frappe.throw(_(PAYMENTS_OFF))
	return billing_service.create_payment_order(invoice, gateway_key=gateway_key)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=200, seconds=3600)
def confirm_invoice_payment(invoice: str, razorpay_order_id: str, razorpay_payment_id: str, razorpay_signature: str) -> dict:
	"""Right after paying a bill (Pay bill), with what the checkout handed back: the bill is marked paid without waiting
	for the webhook. Owner of the active business only. Safe to repeat; the app asks every few seconds.
	{invoice, status, confirmed} — status is the bill's ("paid" once it is)."""
	try:
		tenant = resolve_active_tenant()
		if not tenant:
			raise QttApiError("TENANT_ACCESS_DENIED", "Choose your business first.")
		try:
			require_tenant_role(tenant, _BILLING_MANAGER_ROLES)
		except frappe.PermissionError as exc:
			raise QttApiError("BILLING_ROLE_REQUIRED", str(exc)) from exc
		row = frappe.db.get_value("QTT Payment Transaction", {"gateway_reference": razorpay_order_id}, ["invoice"], as_dict=True)
		if not row or row.invoice != invoice or frappe.db.get_value("QTT Invoice", invoice, "tenant") != tenant:
			raise QttApiError("NOT_FOUND", "This payment isn't for one of your bills.")
		if not billing_service.payments_ready():
			raise QttApiError("PAYMENT_NOT_AVAILABLE", PAYMENTS_OFF)
		out = billing_service.confirm_order_payment(razorpay_order_id, razorpay_payment_id, razorpay_signature)
		if not out["confirmed"]:
			return fail("PAYMENT_NOT_CONFIRMED", "The payment isn't confirmed yet.")
		return ok({"invoice": out["invoice"], "status": out["invoice_status"], "confirmed": True})
	except QttApiError as exc:
		return fail(exc.code, str(exc))
	except frappe.PermissionError:
		frappe.clear_messages()
		return fail("INVALID_SIGNATURE", "This payment can't be checked.")
	except Exception:
		frappe.db.rollback()
		frappe.clear_messages()
		frappe.log_error(title="qtt_platform.api.billing.confirm_invoice_payment failed", message=frappe.get_traceback())
		return fail("PAYMENT_NOT_CONFIRMED", "The payment isn't confirmed yet.")


@frappe.whitelist()
def start_subscription_checkout(product: str) -> dict:
	"""Production-readiness audit, P0 — the missing link between local
	signup (Phase A, deliberately local-subscription-only) and Phase C's
	billing.service.create_razorpay_subscription(), which had no caller
	anywhere in this app until now. Tenant resolved from the active
	session, matching this project's newer customer-facing endpoints
	(change_plan/resume/dashboard/ai.generate) — Owner-only, matching
	create_payment_order()'s own existing billing-action gate above.

	Idempotent: if the tenant's current subscription for `product` is
	already linked to Razorpay, this does NOT call
	create_razorpay_subscription() again (that function itself refuses a
	double-link and would raise) — it returns the existing linkage
	instead, reconstructing a minimal checkout payload
	(subscription_id + key_id) from what's already stored rather than
	persisting a gateway-issued short_url that could go stale. A client
	retrying after a network blip gets a usable response either way,
	never a confusing error for something that already succeeded.
	"""
	try:
		tenant = resolve_active_tenant()
		if not tenant:
			raise QttApiError("TENANT_ACCESS_DENIED", "Choose your business first.")

		try:
			require_tenant_role(tenant, _BILLING_MANAGER_ROLES)
		except frappe.PermissionError as exc:
			raise QttApiError("BILLING_ROLE_REQUIRED", str(exc)) from exc

		subscription = subscription_service.get_current_subscription(tenant, product)
		if not subscription:
			raise QttApiError("SUBSCRIPTION_NOT_FOUND", "No subscription exists for this product.")
		if subscription.status == "cancelled":
			raise QttApiError("SUBSCRIPTION_CANCELLED", "This subscription has already been cancelled.")
		from frappe.utils import flt

		plan = frappe.db.get_value("QTT Plan", subscription.plan, ["is_free", "base_price"], as_dict=True) or {}
		if plan.get("is_free") or not flt(plan.get("base_price")):  # a ₹0 plan can't be made at the gateway (billing doc 6)
			raise QttApiError("PLAN_IS_FREE", "Your plan is free. There's nothing to pay.")

		if not billing_service.payments_ready():
			frappe.log_error(title="Payment gateway not ready",
							 message="QTT Payment Gateway Config › razorpay is off, or its key or secret is missing or can't be read.")
			raise QttApiError("PAYMENT_NOT_AVAILABLE", PAYMENTS_OFF)

		if subscription.razorpay_subscription_id:
			key_id = billing_service.get_gateway_public_key()
			return ok(
				{
					"subscription": subscription.name,
					"razorpay_subscription_id": subscription.razorpay_subscription_id,
					"already_linked": True,
					"checkout": {"subscription_id": subscription.razorpay_subscription_id, "key_id": key_id},
				}
			)

		result = billing_service.create_razorpay_subscription(subscription.name)
		return ok({"subscription": subscription.name, "already_linked": False, **result})

	except QttApiError as exc:
		return fail(exc.code, str(exc))
	except frappe.PermissionError as exc:
		return fail("TENANT_ACCESS_DENIED", str(exc))
	except Exception:  # never the reason itself: it can name the server's own settings (BILL-01, 1.2)
		frappe.clear_messages()
		frappe.log_error(
			title="qtt_platform.api.billing.start_subscription_checkout failed", message=frappe.get_traceback()
		)
		return fail("PAYMENT_NOT_AVAILABLE", PAYMENTS_OFF)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=60, seconds=3600)
def confirm_checkout(razorpay_payment_id: str, razorpay_subscription_id: str, razorpay_signature: str) -> dict:
	"""BILL-04: right after the checkout reports a payment, with the three values it hands back. Owner only, and only for
	the active business's own subscription. Returns {status, payment_method_saved, gateway_status}; the webhook that
	follows changes nothing more."""
	try:
		tenant = resolve_active_tenant()
		if not tenant:
			raise QttApiError("TENANT_ACCESS_DENIED", "Choose your business first.")
		try:
			require_tenant_role(tenant, _BILLING_MANAGER_ROLES)
		except frappe.PermissionError as exc:
			raise QttApiError("BILLING_ROLE_REQUIRED", str(exc)) from exc
		current = frappe.get_all("QTT Tenant Product Subscription Pointer", filters={"tenant": tenant}, pluck="current_subscription")
		name = frappe.db.get_value("QTT Product Subscription", {"name": ["in", current or ["-"]],
																"razorpay_subscription_id": str(razorpay_subscription_id or "-")}, "name")
		if not name:
			raise QttApiError("SUBSCRIPTION_NOT_FOUND", "That payment isn't for this account's plan.")
		subscription = frappe.get_doc("QTT Product Subscription", name)
		result = billing_service.confirm_checkout(subscription, str(razorpay_payment_id or ""), str(razorpay_signature or ""))
		if not result["confirmed"]:
			raise QttApiError("PAYMENT_NOT_CONFIRMED", "We couldn't confirm this payment. Please don't pay again — check back in a minute.")
		return ok({"subscription": name, "status": frappe.db.get_value("QTT Product Subscription", name, "status"),
				   **billing_service.gateway_facts(subscription)})
	except QttApiError as exc:
		return fail(exc.code, str(exc))
	except frappe.PermissionError as exc:
		return fail("TENANT_ACCESS_DENIED", str(exc))
	except Exception:
		frappe.clear_messages()
		frappe.log_error(title="qtt_platform.api.billing.confirm_checkout failed", message=frappe.get_traceback())
		return fail("PAYMENT_NOT_CONFIRMED", "We couldn't confirm this payment. Please don't pay again — check back in a minute.")


@frappe.whitelist(allow_guest=True)
def razorpay_webhook():
	"""No session, no tenant/product/role checks — the signature IS the
	authentication. See billing/service.py's process_webhook() for the
	verify-before-read ordering. X-Razorpay-Event-Id (SaaS lifecycle
	Phase D) is only load-bearing for subscription.* events — see
	process_webhook()'s own docstring; harmless to always pass through."""
	payload_body = frappe.request.get_data()
	signature = frappe.request.headers.get("X-Razorpay-Signature", "")
	gateway_event_id = frappe.request.headers.get("X-Razorpay-Event-Id")

	result = billing_service.process_webhook("razorpay", payload_body, signature, gateway_event_id=gateway_event_id)
	return result


@frappe.whitelist(methods=["GET"])
def my_bills(start: int = 0, page_length: int = 20, status: str | None = None) -> dict:
	"""Business › Plans and billing: every invoice of the business that's open — apps and managed services together —
	newest first, a page at a time. status: open | paid. The owner and admins get Pay now on open ones;
	everyone in the business can see them."""
	from qtt_platform import list_sort
	from qtt_platform.billing import paylink

	tenant = resolve_active_tenant(frappe.session.user)
	if not tenant:
		frappe.throw(_("Choose your business first."), frappe.PermissionError)
	require_tenant_membership(tenant)
	role = frappe.db.get_value("QTT Tenant Membership", {"tenant": tenant, "user": frappe.session.user, "status": "active"}, "tenant_role")
	can_pay = role in ("Tenant Owner", "Tenant Admin")
	start, length = list_sort.page(start, page_length)
	filters = {"tenant": tenant, "status": ["in", ["open", "paid", "void"]]}
	if status in ("open", "paid"):
		filters["status"] = status
	rows = frappe.get_all("QTT Invoice", filters=filters, fields=["name", "amount", "currency", "status", "due_date", "creation"],
						  order_by="FIELD(status, 'open') DESC, creation desc", start=start, page_length=length)
	out = []
	for inv in rows:
		lines = frappe.get_all("QTT Invoice Item", filters={"parent": inv.name, "parenttype": "QTT Invoice"},
							   fields=["description", "amount"], order_by="idx asc")
		out.append({"name": inv.name, "amount": inv.amount, "currency": inv.currency or "INR", "status": inv.status,
					"due_date": str(inv.due_date) if inv.due_date else None, "date": str(inv.creation)[:10],
					"overdue": bool(inv.status == "open" and inv.due_date and str(inv.due_date) < frappe.utils.today()),
					"lines": lines, "pay_url": paylink.payment_url(inv.name) if inv.status == "open" and can_pay else None})
	return {"invoices": out, "has_more": len(rows) == length, "can_pay": can_pay,
			"online_payments": paylink.online_payments_on()}


@frappe.whitelist(methods=["GET"])
def invoice_pdf(name: str):
	"""One of the business's own invoices from QTT as a PDF (Business › Plans and billing). Everyone in the business who
	sees the list can open it; another business's invoice, or one not sent yet, is "Not found."."""
	from qtt_platform import invoice_pdf as pdf

	tenant = resolve_active_tenant(frappe.session.user)
	if not tenant:
		frappe.throw(_("Choose your business first."), frappe.PermissionError)
	require_tenant_membership(tenant)
	if not frappe.db.exists("QTT Invoice", {"name": str(name), "tenant": tenant, "status": ["in", ["open", "paid", "void"]]}):
		frappe.throw(_("Not found."), frappe.DoesNotExistError)
	pdf.respond(str(name))
