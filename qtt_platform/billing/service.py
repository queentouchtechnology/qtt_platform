"""
Invoice/payment lifecycle — the only code path that creates or transitions
a QTT Invoice/QTT Payment/QTT Payment Transaction. Every write uses
ignore_permissions=True, matching the same billing-immutability pattern as
subscription/service.py: no tenant-facing role holds DocPerm on any of
these doctypes.
"""

import json
import re

import frappe
from frappe import _
from frappe.utils import add_days, flt, get_datetime, now_datetime, today

from qtt_platform.ai.services.credit_service import AI_CREDITS_GRANT_FEATURE_KEY, grant_plan_credits
from qtt_platform.audit import write_audit_event
from qtt_platform.billing.gateways.base import SubscriptionCapableGateway
from qtt_platform.billing.gateways.registry import get_gateway
from qtt_platform.subscription import service as subscription_service

#: Razorpay requires either total_count or end_at to bound a subscription
#: (confirmed against their current API docs) — there is no "recurring
#: forever" option. QTT plans are indefinite-until-cancelled, so this is
#: a deliberate, stated stand-in for "effectively unbounded": 10 years of
#: monthly billing. Not a guessed magic number — cancellation is always
#: driven by cancel_razorpay_subscription() below, never by this count
#: running out in practice.
_UNBOUNDED_TOTAL_COUNT = 120


def create_invoice(tenant: str, items: list[dict], *, due_in_days: int = 7) -> "frappe.model.document.Document":
	"""items: [{"subscription": <name>, "description": <str>, "amount": <float>}, ...]
	Created in `draft` status — call issue_invoice() to move it to `open`
	before a payment can be collected against it."""
	total = sum(item["amount"] for item in items)
	invoice = frappe.get_doc(
		{
			"doctype": "QTT Invoice",
			"tenant": tenant,
			"amount": total,
			"status": "draft",
			"due_date": add_days(today(), due_in_days),
			"items": items,
		}
	)
	invoice.insert(ignore_permissions=True)
	return invoice


def issue_invoice(invoice_name: str) -> None:
	frappe.db.set_value("QTT Invoice", invoice_name, "status", "open")


def create_payment_order(invoice_name: str, *, gateway_key: str = "razorpay") -> dict:
	"""Reads amount/currency from the QTT Invoice itself — never from a
	request parameter. This is the concrete fix for the hardening review
	section 10's "no client-controlled amount" requirement: there is no
	code path anywhere in this module that accepts an amount from a
	caller for a real charge."""
	invoice = frappe.get_doc("QTT Invoice", invoice_name)
	if invoice.status not in ("open",):
		frappe.throw(_("Cannot create a payment order for an invoice that isn't open."))

	gateway = get_gateway(gateway_key)
	if not gateway.is_configured():
		frappe.throw(_("Payment gateway '{0}' is not configured.").format(gateway_key))

	# Each tap on Pay used to make a new order, and two orders for one bill can both be paid (billing doc 7): the
	# bill's order that hasn't been paid yet is handed out again.
	frappe.db.get_value("QTT Invoice", invoice_name, "name", for_update=True)
	unpaid = frappe.get_all(
		"QTT Payment Transaction",
		filters={"invoice": invoice_name, "gateway": gateway_key, "status": ["in", ["created", "pending", "failed"]]},
		pluck="gateway_reference", order_by="creation desc", limit=1,
	)
	if unpaid:
		return {"order_id": unpaid[0], "amount": int(round(flt(invoice.amount) * 100)), "currency": invoice.currency or "INR",
				"key_id": get_gateway_public_key(gateway_key), "reused": True}

	order = gateway.create_order(invoice_name=invoice_name, amount=invoice.amount, currency=invoice.currency)

	frappe.get_doc(
		{
			"doctype": "QTT Payment Transaction",
			"invoice": invoice_name,
			"gateway": gateway_key,
			"gateway_reference": order.gateway_order_id,
			"status": "created",
		}
	).insert(ignore_permissions=True)

	return order.client_payload


def process_webhook(
	gateway_key: str, payload_body: bytes, signature: str, *, gateway_event_id: str | None = None
) -> dict:
	"""The one entry point for inbound gateway webhooks. Verifies the
	signature BEFORE reading a single field of the payload (hardening
	review section 10) — an invalid signature is rejected outright, no
	processing, no state change, no exception detail leaked back to the
	caller beyond a generic rejection.

	SaaS lifecycle Phase D: Razorpay delivers BOTH one-time-payment events
	(payment.captured, ...) and subscription lifecycle events
	(subscription.*) to the same configured webhook URL — this function
	now dispatches by event-name prefix, after the one shared signature
	check above. `gateway_event_id` (Razorpay: the X-Razorpay-Event-Id
	header — confirmed unique-per-delivery against Razorpay's own webhook
	docs, not guessed) is only required for the subscription path; the
	existing order/payment path's idempotency (QTT Payment Transaction.
	gateway_reference, unique) is unchanged and doesn't need it.
	"""
	gateway = get_gateway(gateway_key)

	if not gateway.verify_webhook_signature(payload_body, signature):
		_audit_webhook_rejected(gateway_key)
		frappe.throw(_("Invalid webhook signature."), frappe.PermissionError)

	try:
		raw_event_name = json.loads(payload_body).get("event", "")
	except (ValueError, TypeError):
		frappe.throw(_("Malformed webhook payload."), frappe.ValidationError)

	if raw_event_name.startswith("subscription."):
		return _process_subscription_webhook(gateway, gateway_key, payload_body, gateway_event_id)

	return _process_order_webhook(gateway, payload_body)


PAID_EVENT = "payment.captured"
TXN = "QTT Payment Transaction"


def _payment_entity(raw_payload: dict) -> dict:
	return ((raw_payload or {}).get("payload") or {}).get("payment", {}).get("entity") or {}


def _process_order_webhook(gateway, payload_body: bytes) -> dict:
	"""One-time orders. Only `payment.captured` means paid (billing doc 2): `payment.failed` is noted and the order
	stays payable, every other event is answered OK and changes nothing. An order this module didn't make is offered to
	the products (hook `qtt_order_claimers`: f(gateway_key, event) -> True when it was theirs and is dealt with)."""
	event = gateway.parse_webhook_event(payload_body)
	if event.event_type != PAID_EVENT:
		if event.event_type == "payment.failed" and event.gateway_reference:
			row = frappe.db.get_value(TXN, {"gateway_reference": event.gateway_reference}, ["name", "status"], as_dict=True)
			if row and row.status in ("created", "pending"):
				frappe.db.set_value(TXN, row.name, {"status": "failed", "raw_payload": json.dumps(event.raw_payload)})
		return {"ok": True, "ignored": event.event_type}

	if not frappe.db.exists(TXN, {"gateway_reference": event.gateway_reference}):
		for path in frappe.get_hooks("qtt_order_claimers") or []:
			if frappe.get_attr(path)(getattr(gateway, "gateway_key", "razorpay"), event):
				return {"ok": True, "claimed": True}
		# Never trust a tenant/invoice id the payload may carry: an order we didn't make has nothing to pay.
		frappe.throw(_("No matching payment transaction for this webhook."), frappe.ValidationError)

	return settle_order(event.gateway_reference, amount=event.amount, currency=event.currency,
						raw_payload=event.raw_payload, source="webhook")


def settle_order(order_id: str, *, amount: float, currency: str | None, raw_payload: dict | None = None,
				 source: str = "webhook") -> dict:
	"""A captured payment for one of our orders → its bill is paid. Safe to repeat, and the webhook and the app's confirm
	can arrive together (the order's row is locked). The amount and currency must be the bill's: otherwise nothing is
	marked paid and it is logged. A bill already cancelled (void) is paid and the products are told
	(hook `qtt_invoice_paid`: f(invoice, late)); a bill already paid on another order is recorded for a refund."""
	row = frappe.db.get_value(TXN, {"gateway_reference": order_id}, ["name", "status", "invoice"], as_dict=True, for_update=True)
	if not row:
		frappe.throw(_("No matching payment transaction for this order."), frappe.ValidationError)
	invoice = frappe.db.get_value("QTT Invoice", row.invoice, ["name", "tenant", "amount", "currency", "status"], as_dict=True,
								  for_update=True)
	if row.status == "succeeded":
		return {"ok": True, "already_processed": True, "invoice": invoice.name, "invoice_status": invoice.status}

	want, got = (invoice.currency or "INR").upper(), (currency or "INR").upper()
	if round(flt(amount), 2) != round(flt(invoice.amount), 2) or want != got:
		frappe.log_error(title="Payment doesn't match its bill",
						 message=f"Order {order_id} ({source}): paid {amount} {got}, bill {invoice.name} is {invoice.amount} {want}. "
						 "Nothing was marked paid.")
		write_audit_event("payment_mismatch", tenant=invoice.tenant, target_doctype="QTT Invoice", target_name=invoice.name,
						  metadata={"order": order_id, "paid": flt(amount), "currency": got, "billed": flt(invoice.amount), "source": source})
		return {"ok": True, "mismatch": True, "invoice": invoice.name, "invoice_status": invoice.status}

	transaction = frappe.get_doc(TXN, row.name)
	transaction.status = "succeeded"
	if raw_payload:
		transaction.raw_payload = json.dumps(raw_payload)
	payment = frappe.get_doc({"doctype": "QTT Payment", "invoice": invoice.name, "amount": flt(amount), "currency": got,
							  "status": "succeeded", "paid_at": now_datetime()}).insert(ignore_permissions=True)
	transaction.payment = payment.name
	transaction.save(ignore_permissions=True)

	before = invoice.status
	if before == "open":
		_mark_invoice_paid_and_activate_subscriptions(invoice.name)
	elif before == "void":
		frappe.db.set_value("QTT Invoice", invoice.name, "status", "paid")
		write_audit_event("payment_received_late", tenant=invoice.tenant, target_doctype="QTT Invoice", target_name=invoice.name,
						  metadata={"order": order_id, "source": source})
	elif before == "paid":
		frappe.log_error(title="A bill was paid twice", message=f"Bill {invoice.name} was already paid; order {order_id} paid "
						 f"{amount} {got} again (payment {payment.name}). Refund it.")
		write_audit_event("payment_duplicate", tenant=invoice.tenant, target_doctype="QTT Payment", target_name=payment.name,
						  metadata={"invoice": invoice.name, "order": order_id})
	if before in ("open", "void"):
		for path in frappe.get_hooks("qtt_invoice_paid") or []:
			try:
				frappe.get_attr(path)(invoice.name, before == "void")
			except Exception:
				frappe.log_error(title=f"After bill {invoice.name} was paid: {path} failed", message=frappe.get_traceback())
	return {"ok": True, "invoice": invoice.name, "invoice_status": "paid"}


PAYMENT_ID = re.compile(r"^pay_[A-Za-z0-9]{6,40}$")
ORDER_ID = re.compile(r"^order_[A-Za-z0-9]{6,40}$")


def captured_payment(order_id: str, payment_id: str, signature: str, *, gateway_key: str = "razorpay") -> dict | None:
	"""What the checkout handed back, checked: the signature (HMAC of "order_id|payment_id"), then the gateway's own
	record. The payment dict when it is captured for this order; None when not (yet). Raises PermissionError when the
	signature is wrong."""
	if not (ORDER_ID.match(str(order_id or "")) and PAYMENT_ID.match(str(payment_id or ""))):
		frappe.throw(_("This payment can't be checked."), frappe.PermissionError)
	gateway = get_gateway(gateway_key)
	if not gateway.verify_order_signature(order_id=order_id, payment_id=payment_id, signature=signature):
		frappe.throw(_("This payment can't be checked."), frappe.PermissionError)
	pay = gateway.fetch_payment(payment_id)
	if pay.get("order_id") != order_id or pay.get("status") != "captured":
		return None
	return pay


def confirm_order_payment(order_id: str, payment_id: str, signature: str, *, gateway_key: str = "razorpay") -> dict:
	"""The app's check right after paying a bill, for when the webhook is late (billing doc 7). Safe to repeat.
	{invoice, invoice_status, confirmed}."""
	pay = captured_payment(order_id, payment_id, signature, gateway_key=gateway_key)
	if not pay:
		invoice = frappe.db.get_value(TXN, {"gateway_reference": order_id}, "invoice")
		return {"invoice": invoice, "invoice_status": frappe.db.get_value("QTT Invoice", invoice, "status"), "confirmed": False}
	out = settle_order(order_id, amount=flt(pay.get("amount")) / 100, currency=pay.get("currency"),
					   raw_payload={"payload": {"payment": {"entity": pay}}}, source="confirm")
	return {"invoice": out["invoice"], "invoice_status": out["invoice_status"], "confirmed": not out.get("mismatch")}


def _mark_invoice_paid_and_activate_subscriptions(invoice_name: str) -> None:
	invoice = frappe.get_doc("QTT Invoice", invoice_name)
	# State-transition validation (hardening review section 10) — a stale
	# or duplicate webhook cannot un-void or re-pay an invoice that isn't
	# currently open.
	if invoice.status != "open":
		return
	invoice.status = "paid"
	invoice.save(ignore_permissions=True)
	write_audit_event(
		"payment_received", tenant=invoice.tenant, target_doctype="QTT Invoice", target_name=invoice.name
	)
	# Activating/renewing the subscription(s) this invoice covers is
	# deliberately left to whatever created the invoice in the first place
	# (api/subscription.py's subscribe()/change_plan() already activate a
	# subscription at creation time, independent of payment) — this
	# function's job ends at "the invoice is paid," matching the narrow
	# scope of what a webhook should decide.


def refund_payment(payment_name: str, amount: float, *, reference: str | None = None) -> "frappe.model.document.Document":
	"""Creates a NEW QTT Payment row — the original is never mutated, per
	the hardening review section 11's append-only classification.
	Idempotent per original payment: a payment can only be refunded once
	in this simple model (no partial-refund tracking) — a second call
	against an already-refunded payment returns the existing refund
	rather than creating a duplicate."""
	original = frappe.get_doc("QTT Payment", payment_name)
	if original.status != "succeeded":
		frappe.throw(_("Can only refund a succeeded payment."))

	existing_refund_name = frappe.db.exists("QTT Payment", {"refund_of": original.name})
	if existing_refund_name:
		return frappe.get_doc("QTT Payment", existing_refund_name)

	refund = frappe.get_doc(
		{
			"doctype": "QTT Payment",
			"invoice": original.invoice,
			"amount": amount,
			"currency": original.currency,
			"status": "refunded",
			"paid_at": now_datetime(),
			"refund_of": original.name,
		}
	)
	refund.insert(ignore_permissions=True)

	tenant = frappe.db.get_value("QTT Invoice", original.invoice, "tenant")
	write_audit_event(
		"payment_refunded",
		tenant=tenant,
		target_doctype="QTT Payment",
		target_name=refund.name,
		metadata={"original_payment": original.name, "amount": amount, "reference": reference},
	)
	return refund


def reconcile_payments() -> list[dict]:
	"""The recoverable-state mechanism from the hardening review section
	24: scans for QTT Payment(status=succeeded) whose invoice is not
	marked paid (the rare case where the payment write succeeded but the
	invoice-status write that should accompany it didn't — normally
	impossible given both happen in one Frappe request transaction, but
	this is the safety net for whatever edge case defeats that).
	Registered as a daily scheduled job in hooks.py (SaaS lifecycle
	Phase I) — Phase 8's reconcile_wallet() (AI credits, a different
	subsystem) remains unscheduled, out of this phase's scope."""
	corrections = []
	succeeded_payments = frappe.get_all(
		"QTT Payment", filters={"status": "succeeded"}, fields=["name", "invoice"]
	)
	for row in succeeded_payments:
		invoice_status = frappe.db.get_value("QTT Invoice", row.invoice, "status")
		if invoice_status not in ("paid",):
			frappe.db.set_value("QTT Invoice", row.invoice, "status", "paid")
			corrections.append({"invoice": row.invoice, "payment": row.name, "corrected_to": "paid"})
	return corrections


def _audit_webhook_rejected(gateway_key: str) -> None:
	write_audit_event("security_violation", metadata={"reason": "invalid_webhook_signature", "gateway": gateway_key})
	frappe.log_error(
		title=f"Rejected webhook: invalid signature ({gateway_key})",
		message="A webhook with an invalid signature was rejected.",
	)


# ---------------------------------------------------------------------------
# SaaS lifecycle Phase C — Razorpay Subscriptions integration. Everything
# above this point (Orders/Invoice/Payment) is unchanged. These functions
# are the ONLY code path that creates/cancels an external Razorpay
# subscription; they never fake success — every one either returns a real
# gateway response or raises. Webhook event PROCESSING / the
# trial->active->past_due->suspended state machine is Phase D, directly
# below this block.
# ---------------------------------------------------------------------------


def payments_ready(gateway_key: str = "razorpay") -> bool:
	"""Switched on, with a key and a secret this site can read."""
	try:
		return bool(get_gateway(gateway_key).is_configured())
	except Exception:
		return False


def _require_subscription_capable_gateway(gateway_key: str) -> SubscriptionCapableGateway:
	gateway = get_gateway(gateway_key)
	if not isinstance(gateway, SubscriptionCapableGateway):
		frappe.throw(_("Payment gateway '{0}' does not support recurring subscriptions.").format(gateway_key))
	if not gateway.is_configured():
		# Without this check, create_plan()/create_subscription() go straight
		# to the gateway's HTTP call with a blank/missing key_id or
		# key_secret — requests' Basic Auth handling then raises a raw
		# TypeError (not a frappe.ValidationError), which start_subscription_
		# checkout()'s bare `except Exception` swallows into an opaque
		# "Could not start checkout" with no indication a System Manager
		# just needs to fill in QTT Payment Gateway Config. Fail here
		# instead, with a message that actually says what's wrong.
		frappe.throw(_("Payment gateway '{0}' is not configured yet.").format(gateway_key))
	return gateway


def ensure_razorpay_plan(plan_name: str, *, gateway_key: str = "razorpay") -> str:
	"""Reuse-first (Part 12 — 'create/reuse Razorpay Plans rather than
	creating a new Razorpay plan on every signup'): returns QTT Plan's
	existing razorpay_plan_id if already set; otherwise creates the
	Razorpay Plan exactly once and stores the id. Safe to call on every
	subscription creation for the same QTT Plan — a second call is a
	no-op DB read, never a second Razorpay API call."""
	plan = frappe.get_doc("QTT Plan", plan_name)
	if plan.razorpay_plan_id:
		return plan.razorpay_plan_id

	gateway = _require_subscription_capable_gateway(gateway_key)
	razorpay_plan_id = gateway.create_plan(
		name=f"{plan.display_name} ({plan.product})",
		amount=plan.base_price,
		currency="INR",
		period=plan.billing_period,
	)
	frappe.db.set_value("QTT Plan", plan.name, "razorpay_plan_id", razorpay_plan_id)
	write_audit_event(
		"razorpay_plan_created",
		product=plan.product,
		target_doctype="QTT Plan",
		target_name=plan.name,
		metadata={"razorpay_plan_id": razorpay_plan_id},
	)
	return razorpay_plan_id


def create_razorpay_subscription(subscription_name: str, *, gateway_key: str = "razorpay") -> dict:
	"""Creates the EXTERNAL Razorpay subscription for an already-created
	LOCAL QTT Product Subscription (qtt_platform.subscription.service.
	create_subscription() — unmodified) and links the two via
	razorpay_subscription_id. If the local subscription is currently
	trialing, its trial_end (Phase C field) becomes Razorpay's start_at —
	the customer authorizes now, the first real charge happens at
	trial_end. Idempotent guard: refuses to double-link an already-linked
	subscription rather than silently creating a second external
	subscription for it."""
	subscription = frappe.get_doc("QTT Product Subscription", subscription_name)
	if subscription.razorpay_subscription_id:
		frappe.throw(_("This subscription is already linked to a Razorpay subscription."))

	razorpay_plan_id = ensure_razorpay_plan(subscription.plan, gateway_key=gateway_key)
	gateway = _require_subscription_capable_gateway(gateway_key)

	start_at = None
	if subscription.status == "trialing" and subscription.trial_end:
		if str(subscription.trial_end) > today():
			start_at = int(get_datetime(subscription.trial_end).timestamp())
	elif subscription.status == "active" and str(subscription.current_period_end) > today() and frappe.db.exists(
			"QTT Audit Log", {"event_type": RELEASED_EVENT, "target_name": subscription.name}):
		# Cancelled, then kept (release_gateway_subscription): this period is paid, so the next charge is at its end.
		start_at = int(get_datetime(subscription.current_period_end).timestamp())

	result = gateway.create_subscription(
		gateway_plan_id=razorpay_plan_id,
		total_count=_UNBOUNDED_TOTAL_COUNT,
		start_at=start_at,
		customer_notify=True,
		notes={"qtt_tenant": subscription.tenant, "qtt_subscription": subscription.name},
	)

	frappe.db.set_value(
		"QTT Product Subscription", subscription.name, "razorpay_subscription_id", result.gateway_subscription_id
	)
	write_audit_event(
		"razorpay_subscription_created",
		tenant=subscription.tenant,
		product=subscription.product,
		target_doctype="QTT Product Subscription",
		target_name=subscription.name,
		metadata={"razorpay_subscription_id": result.gateway_subscription_id, "start_at": start_at},
	)

	return {"razorpay_subscription_id": result.gateway_subscription_id, "checkout": result.client_payload}


def cancel_razorpay_subscription(
	subscription_name: str, *, cancel_at_cycle_end: bool = True, gateway_key: str = "razorpay"
) -> bool:
	"""Cancels the EXTERNAL Razorpay subscription linked to a local QTT
	Product Subscription. Returns False (a safe no-op, not an error) if
	the local subscription was never linked to Razorpay at all — e.g. a
	Phase A-era trial that never converted. Does NOT touch the local
	QTT Product Subscription.status/cancel_at_period_end/cancelled_at
	fields itself — deciding local state transitions from a cancellation
	is Phase D's job (qtt_platform.subscription.service.cancel_subscription
	already owns the local half of this, unmodified)."""
	subscription = frappe.get_doc("QTT Product Subscription", subscription_name)
	if not subscription.razorpay_subscription_id:
		return False

	gateway = _require_subscription_capable_gateway(gateway_key)
	gateway.cancel_subscription(
		gateway_subscription_id=subscription.razorpay_subscription_id, cancel_at_cycle_end=cancel_at_cycle_end
	)
	write_audit_event(
		"razorpay_subscription_cancel_requested",
		tenant=subscription.tenant,
		product=subscription.product,
		target_doctype="QTT Product Subscription",
		target_name=subscription.name,
		metadata={"cancel_at_cycle_end": cancel_at_cycle_end},
	)
	return True


#: Audit events: the gateway was asked to end a subscription; its id was let go because the owner kept the plan.
CANCEL_EVENT = "razorpay_subscription_cancel_requested"
RELEASED_EVENT = "gateway_subscription_released"


def gateway_cancel_scheduled(subscription) -> bool:
	"""Was the gateway really asked to end this subscription for its current cancellation?"""
	if not subscription.razorpay_subscription_id or not subscription.cancellation_requested_at:
		return False
	return bool(frappe.db.exists("QTT Audit Log", {"event_type": CANCEL_EVENT, "target_name": subscription.name,
												   "creation": [">=", subscription.cancellation_requested_at]}))


def release_gateway_subscription(subscription) -> None:
	"""The owner kept a plan whose gateway subscription is already set to end (there is no way to undo that at the
	gateway): let that id go, so checkout makes a new one starting when the paid period ends. The old one's last
	"cancelled" event then finds no subscription here and changes nothing."""
	old = subscription.razorpay_subscription_id
	frappe.db.set_value("QTT Product Subscription", {"razorpay_subscription_id": old}, "razorpay_subscription_id", None)
	subscription.razorpay_subscription_id = None
	write_audit_event(RELEASED_EVENT, tenant=subscription.tenant, product=subscription.product,
					  target_doctype="QTT Product Subscription", target_name=subscription.name,
					  metadata={"razorpay_subscription_id": old})


def retry_gateway_cancellations() -> list[str]:
	"""Daily: a plan the owner cancelled while the gateway couldn't be reached would go on being charged. Ask again."""
	done = []
	for name in frappe.get_all("QTT Product Subscription", filters={"cancel_at_period_end": 1, "razorpay_subscription_id": ["is", "set"],
																	"cancellation_requested_at": ["is", "set"]}, pluck="name"):
		subscription = frappe.get_doc("QTT Product Subscription", name)
		if gateway_cancel_scheduled(subscription):
			continue
		try:
			cancel_razorpay_subscription(name, cancel_at_cycle_end=subscription.status not in ("cancelled", "trialing"))
			done.append(name)
		except Exception:
			frappe.log_error(title=f"Gateway cancellation still failing for {name}", message=frappe.get_traceback())
	return done


#: Events after which the gateway holds a working payment method for the subscription.
_METHOD_SAVED_EVENTS = ("subscription.authenticated", "subscription.activated", "subscription.charged", "subscription.resumed",
						"checkout.confirmed")


def gateway_facts(subscription) -> dict:
	"""{payment_method_saved, gateway_status, last_gateway_event_at} from the events received for this subscription
	(BILL-04: the app can tell "payment method saved" from "the page was closed")."""
	out = {"payment_method_saved": False, "gateway_status": None, "last_gateway_event_at": None}
	sid = subscription.razorpay_subscription_id
	if not sid:
		return out
	rows = frappe.get_all("QTT Webhook Event", filters={"gateway_subscription_id": sid}, fields=["event_type", "received_at", "raw_payload"],
						  order_by="received_at desc", limit=10)
	if rows:
		out["last_gateway_event_at"] = str(rows[0].received_at)
	for r in rows:
		status = _entity(r.raw_payload, "subscription").get("status")
		if status:
			out["gateway_status"] = status
			break
	out["payment_method_saved"] = bool(frappe.db.exists("QTT Webhook Event", {"gateway_subscription_id": sid,
																			  "event_type": ["in", _METHOD_SAVED_EVENTS]}))
	return out


def _entity(raw_payload: str | None, kind: str) -> dict:
	try:
		return ((json.loads(raw_payload or "{}").get("payload") or {}).get(kind) or {}).get("entity") or {}
	except (ValueError, AttributeError):
		return {}


def mask_method(payment: dict) -> dict | None:
	"""A payment's method as people may see it: never the full number or UPI address (pure)."""
	kind = payment.get("method")
	if kind == "upi":
		name, at, handle = str(payment.get("vpa") or "").partition("@")
		return {"kind": "upi", "label": f"UPI · {name[:2]}•••@{handle}" if at else "UPI"}
	if kind == "card":
		last4 = str((payment.get("card") or {}).get("last4") or "")[-4:]
		return {"kind": "card", "label": f"Card ending {last4}" if last4 else "Card"}
	if kind in ("netbanking", "emandate"):
		return {"kind": kind, "label": f"Net banking · {payment['bank']}" if payment.get("bank") else "Net banking"}
	return {"kind": str(kind), "label": str(kind).replace("_", " ").title()} if kind else None


def saved_payment_method(subscription) -> dict | None:
	"""The masked method of the newest payment the gateway told us about; None when there isn't one."""
	sid = subscription.razorpay_subscription_id if subscription else None
	if not sid:
		return None
	for raw in frappe.get_all("QTT Webhook Event", filters={"gateway_subscription_id": sid,
															"event_type": ["in", _METHOD_SAVED_EVENTS]},
							  pluck="raw_payload", order_by="received_at desc", limit=10):
		found = mask_method(_entity(raw, "payment"))
		if found:
			return found
	return None


def confirm_checkout(subscription, payment_id: str, signature: str, *, gateway_key: str = "razorpay") -> dict:
	"""After the checkout says it's paid: check its signature, then ask the gateway for the subscription's own status and
	apply it, the same way the webhook does. Safe to repeat, and the webhook that follows changes nothing more."""
	gateway = _require_subscription_capable_gateway(gateway_key)
	sid = subscription.razorpay_subscription_id
	if not gateway.verify_checkout_signature(payment_id=payment_id, gateway_subscription_id=sid, signature=signature):
		return {"confirmed": False}
	try:
		status = gateway.fetch_subscription_status(gateway_subscription_id=sid)
	except Exception:
		frappe.log_error(title=f"confirm_checkout: status not read for {sid}", message=frappe.get_traceback())
		status = None
	event_id = f"checkout:{payment_id}"
	if not frappe.db.exists("QTT Webhook Event", {"gateway_event_id": event_id}):
		frappe.get_doc({"doctype": "QTT Webhook Event", "gateway": gateway_key, "gateway_event_id": event_id,
						"event_type": "checkout.confirmed", "gateway_subscription_id": sid, "received_at": now_datetime(),
						"raw_payload": json.dumps({"payload": {"subscription": {"entity": {"id": sid, "status": status}}}})}
					   ).insert(ignore_permissions=True, ignore_if_duplicate=True)
	local = _RAZORPAY_STATUS_TO_LOCAL.get(status)
	if local == "active":  # only ever turns a plan on here; anything else is the webhook's job
		_apply_subscription_status_transition(subscription, local, source="checkout.confirmed", gateway_status=status)
	return {"confirmed": True, "gateway_status": status}


def get_gateway_public_key(gateway_key: str = "razorpay") -> str | None:
	"""The gateway's own PUBLIC key_id only — never key_secret/
	webhook_secret, which stay behind their Password fieldtype and are
	only ever read server-side inside the gateway adapter itself
	(razorpay_gateway.py). Lets a client re-open checkout for an
	already-linked subscription (api/billing.py::start_subscription_checkout())
	without this app persisting a gateway-issued short_url that could go
	stale — key_id plus a stored razorpay_subscription_id is enough for
	the Razorpay Flutter SDK to open checkout again."""
	return frappe.db.get_value("QTT Payment Gateway Config", gateway_key, "key_id")


def sync_razorpay_plan_change(subscription_name: str, new_plan_name: str, *, immediate: bool, gateway_key: str = "razorpay") -> dict | None:
	"""SaaS lifecycle Phase E — the ONLY place that PATCHes Razorpay's
	plan on an existing subscription (billing/gateways/razorpay_gateway.py's
	update_subscription_plan(), PATCH /v1/subscriptions/:id). Reuses
	ensure_razorpay_plan() (Phase C, unmodified) so the target plan's
	Razorpay-side id is created/reused exactly once, same as at initial
	subscription creation. `immediate=True` -> schedule_change_at="now"
	(the upgrade policy); `immediate=False` -> "cycle_end" (the downgrade
	policy) — this app's own upgrade/downgrade classification is decided
	by the caller (api/subscription.py), never re-derived here.

	Returns None (a safe no-op, not an error) if the local subscription
	was never linked to Razorpay at all — mirrors
	cancel_razorpay_subscription()'s identical reasoning, and matters for
	plan changes tested/used in a purely local (no Razorpay) environment.
	Never fakes success: raises on any real gateway failure, letting the
	caller decide what "the local state must not diverge from this" means
	for its own case (api/subscription.py's change_plan() is the one
	that enforces Part 14's ordering — call this BEFORE any local write).
	"""
	subscription = frappe.get_doc("QTT Product Subscription", subscription_name)
	if not subscription.razorpay_subscription_id:
		return None

	razorpay_plan_id = ensure_razorpay_plan(new_plan_name, gateway_key=gateway_key)
	gateway = _require_subscription_capable_gateway(gateway_key)

	result = gateway.update_subscription_plan(
		gateway_subscription_id=subscription.razorpay_subscription_id,
		gateway_plan_id=razorpay_plan_id,
		schedule_change_at="now" if immediate else "cycle_end",
	)
	write_audit_event(
		"razorpay_subscription_plan_change_synced",
		tenant=subscription.tenant,
		product=subscription.product,
		target_doctype="QTT Product Subscription",
		target_name=subscription.name,
		metadata={"new_plan": new_plan_name, "immediate": immediate, "razorpay_plan_id": razorpay_plan_id},
	)
	return result


# ---------------------------------------------------------------------------
# SaaS lifecycle Phase D — subscription webhook processing, the
# trial/active/past_due/suspended/cancelled state machine, and
# reconciliation. Everything above this point (Orders, Phase C's
# create/cancel-subscription functions) is unchanged.
# ---------------------------------------------------------------------------

#: Razorpay's subscription EVENT NAMES (webhook `event` field, confirmed
#: against Razorpay's current webhook documentation) -> this app's own
#: QTT Product Subscription.status vocabulary. A deliberate, documented
#: design decision this project made — Razorpay does not publish a
#: canonical "map our events to your states" table:
#:   - subscription.authenticated: customer completed checkout
#:     authorization; not itself a status change (still whatever the
#:     local trial/active state already was) — only triggers the
#:     razorpay_customer_id backfill below.
#:   - subscription.activated / subscription.charged / subscription.resumed:
#:     a real, currently-billing subscription -> "active" — also the
#:     RECOVERY path out of "past_due"/"suspended".
#:   - subscription.pending: Razorpay is mid-retry after a failed charge,
#:     inside ITS OWN grace period -> "past_due".
#:   - subscription.halted: Razorpay's own retry/grace period is
#:     exhausted -> "suspended" (Part 25's "if grace period expires").
#:   - subscription.paused: -> "suspended" — this app's own state
#:     diagram has no separate "paused" state; "suspended" is the
#:     closest existing local value.
#:   - subscription.cancelled / subscription.completed: -> "cancelled".
#:   - subscription.updated: informational only (e.g. quantity/notes
#:     changed on Razorpay's side) — no local status change.
_SUBSCRIPTION_EVENT_TO_LOCAL_STATUS: dict[str, str | None] = {
	"subscription.authenticated": None,
	"subscription.activated": "active",
	"subscription.charged": "active",
	"subscription.resumed": "active",
	"subscription.pending": "past_due",
	"subscription.halted": "suspended",
	"subscription.paused": "suspended",
	"subscription.cancelled": "cancelled",
	"subscription.completed": "cancelled",
	"subscription.updated": None,
}

#: Razorpay's raw subscription `status` values (from GET
#: /v1/subscriptions/:id, confirmed against Razorpay's current API docs)
#: -> this app's local status. Used by reconcile_subscriptions() only —
#: the webhook handler uses the event-name table above, since an event
#: name carries slightly more intent than a bare status snapshot (this
#: app doesn't need the distinction for its own state machine, but keeps
#: the two tables separate rather than conflating "what Razorpay told us
#: happened" with "what Razorpay says is true right now").
_RAZORPAY_STATUS_TO_LOCAL: dict[str, str | None] = {
	"created": None,
	"authenticated": None,
	"active": "active",
	"pending": "past_due",
	"halted": "suspended",
	"cancelled": "cancelled",
	"completed": "cancelled",
	"expired": "cancelled",
}


def _process_subscription_webhook(
	gateway: SubscriptionCapableGateway, gateway_key: str, payload_body: bytes, gateway_event_id: str | None
) -> dict:
	event = gateway.parse_subscription_webhook_event(payload_body)

	if not gateway_event_id:
		# Razorpay's documented idempotency key (Part 17: "use the gateway
		# event ID as an idempotency key where available") is a header,
		# not a payload field — a delivery missing it can't be
		# deduplicated at all. Fail closed rather than silently risking
		# double-processing a redelivered event.
		frappe.throw(_("Missing webhook event id."), frappe.ValidationError)

	if not _record_webhook_event_once(gateway_key, gateway_event_id, event):
		return {"ok": True, "already_processed": True}

	subscription_name = frappe.db.get_value(
		"QTT Product Subscription", {"razorpay_subscription_id": event.gateway_subscription_id}, "name"
	)
	if not subscription_name:
		# A webhook for a subscription id this app has no local record of
		# — flag it, don't crash the whole delivery (Razorpay would just
		# keep retrying a 5xx indefinitely). Not necessarily malicious —
		# could be a stale/foreign test event — but worth an audit trail.
		write_audit_event(
			"security_violation",
			metadata={
				"reason": "webhook_for_unknown_subscription",
				"gateway_subscription_id": event.gateway_subscription_id,
			},
		)
		return {"ok": True, "unrecognized_subscription": True}

	subscription = frappe.get_doc("QTT Product Subscription", subscription_name)

	if event.customer_id:
		_backfill_tenant_razorpay_customer_id(subscription.tenant, event.customer_id)

	if event.event_type in ("subscription.activated", "subscription.charged"):
		_move_period(subscription, event.raw_payload)

	new_status = _SUBSCRIPTION_EVENT_TO_LOCAL_STATUS.get(event.event_type)
	if new_status:
		_apply_subscription_status_transition(
			subscription, new_status, source=event.event_type, gateway_status=event.status
		)

	if event.event_type == "subscription.charged":
		_record_subscription_charge(subscription, event.raw_payload)
		# SaaS lifecycle Phase E section 15: "webhook processing must
		# reconcile ... scheduled plan" — a subscription.charged event
		# means a new billing cycle genuinely started on Razorpay's side,
		# which is exactly when a pending scheduled downgrade (Phase E's
		# scheduled_plan/scheduled_plan_effective_date) should actually
		# apply. apply_scheduled_plan_change() itself is a safe no-op if
		# nothing is scheduled or the effective date hasn't arrived yet —
		# called unconditionally rather than pre-checked here so the one
		# "is this due" decision lives in exactly one place.
		subscription_service.apply_scheduled_plan_change(subscription.name)

	return {"ok": True}


def _move_period(subscription, raw_payload: dict) -> None:
	"""A new paid period: take its start and end from the gateway. Without this the plan kept showing its first period's
	end, and cancelling "at the period end" a month later ended the plan at once."""
	from datetime import datetime
	from zoneinfo import ZoneInfo

	entity = ((raw_payload.get("payload") or {}).get("subscription") or {}).get("entity") or {}
	start, end = entity.get("current_start"), entity.get("current_end")
	if not (start and end):
		return
	tz = ZoneInfo(frappe.utils.get_system_timezone())
	first, last = (datetime.fromtimestamp(int(t), tz).date() for t in (start, end))
	if last <= first or (subscription.current_period_end and str(last) <= str(subscription.current_period_end)
						 and subscription.status == "active"):
		return  # an old event arriving late never moves the period back
	subscription.current_period_start, subscription.current_period_end = first, last
	if subscription.cancel_at_period_end:
		subscription.effective_end_date = last
	subscription.save(ignore_permissions=True)


def _record_webhook_event_once(gateway_key: str, gateway_event_id: str, event) -> bool:
	"""Returns True the first time this event id is seen (caller should
	process it), False for a redelivery (caller should no-op). Same
	insert-then-catch-UniqueValidationError pattern as
	qtt_platform.subscription.service.activate_pointer() — the
	database's own unique index on gateway_event_id (QTT Webhook Event's
	own DocType JSON) is the actual concurrency guarantee, not this
	function's own logic."""
	try:
		frappe.get_doc(
			{
				"doctype": "QTT Webhook Event",
				"gateway": gateway_key,
				"gateway_event_id": gateway_event_id,
				"event_type": event.event_type,
				"gateway_subscription_id": event.gateway_subscription_id,
				"received_at": now_datetime(),
				"raw_payload": json.dumps(event.raw_payload),
			}
		).insert(ignore_permissions=True)
		return True
	except frappe.UniqueValidationError:
		return False


def _apply_subscription_status_transition(subscription, new_status: str, *, source: str, gateway_status: str) -> None:
	"""`new_status` is already this app's own vocabulary — both callers
	(the webhook handler above, reconcile_subscriptions below) resolve
	their own gateway-specific value to a local status BEFORE calling
	this, so this function has exactly one job: apply it, and audit it,
	only if it's actually a change (no duplicate audit noise for a
	redundant confirmation of the state already recorded)."""
	if new_status == subscription.status:
		return
	if (new_status == "cancelled" and subscription.cancel_at_period_end and subscription.effective_end_date
			and str(subscription.effective_end_date) > today()):
		return  # the owner cancelled "at the end": the plan runs until then (finalize_pending_cancellations ends it)

	previous_status = subscription.status
	subscription.status = new_status
	if new_status == "cancelled":
		subscription.cancelled_at = now_datetime()
		subscription.effective_end_date = today()
	subscription.save(ignore_permissions=True)

	write_audit_event(
		f"subscription_{new_status}",
		tenant=subscription.tenant,
		product=subscription.product,
		target_doctype="QTT Product Subscription",
		target_name=subscription.name,
		metadata={"from": previous_status, "to": new_status, "source": source, "gateway_status": gateway_status},
	)


def _backfill_tenant_razorpay_customer_id(tenant: str, customer_id: str) -> None:
	"""QTT Tenant.razorpay_customer_id (Phase C field) is deliberately
	NOT set at subscription-creation time — see create_razorpay_
	subscription()'s own docstring for why Razorpay's API gives no way to
	do that. This is where it actually gets set: the first webhook that
	reports one, and kept in sync thereafter."""
	current = frappe.db.get_value("QTT Tenant", tenant, "razorpay_customer_id")
	if current != customer_id:
		frappe.db.set_value("QTT Tenant", tenant, "razorpay_customer_id", customer_id)


def _record_subscription_charge(subscription, raw_payload: dict) -> None:
	"""A successful recurring charge (Part 19/20) — reuses the existing
	QTT Invoice/QTT Payment/QTT Payment Transaction architecture exactly
	as the Orders flow does, just entered from the subscription side.
	Idempotent per gateway payment id (QTT Payment Transaction.
	gateway_reference is already unique) — belt-and-suspenders alongside
	_record_webhook_event_once's own event-id dedup above, in case the
	same underlying payment were ever reported under two different
	gateway_event_ids."""
	payment_entity = raw_payload.get("payload", {}).get("payment", {}).get("entity", {})
	gateway_payment_id = payment_entity.get("id")
	if not gateway_payment_id:
		return  # nothing to record without a real payment reference

	if frappe.db.exists("QTT Payment Transaction", {"gateway_reference": gateway_payment_id}):
		return

	amount = (payment_entity.get("amount") or 0) / 100  # paise -> rupees, same convention as the Orders flow
	currency = payment_entity.get("currency", "INR")

	invoice = create_invoice(
		subscription.tenant,
		[
			{
				"subscription": subscription.name,
				"description": f"{subscription.product} subscription renewal",
				"amount": amount,
			}
		],
	)
	frappe.db.set_value("QTT Invoice", invoice.name, "status", "paid")

	frappe.get_doc(
		{
			"doctype": "QTT Payment Transaction",
			"invoice": invoice.name,
			"gateway": "razorpay",
			"gateway_reference": gateway_payment_id,
			"status": "succeeded",
			"raw_payload": json.dumps(raw_payload),
		}
	).insert(ignore_permissions=True)

	frappe.get_doc(
		{
			"doctype": "QTT Payment",
			"invoice": invoice.name,
			"amount": amount,
			"currency": currency,
			"status": "succeeded",
			"paid_at": now_datetime(),
		}
	).insert(ignore_permissions=True)

	write_audit_event(
		"payment_received",
		tenant=subscription.tenant,
		product=subscription.product,
		target_doctype="QTT Invoice",
		target_name=invoice.name,
		metadata={"subscription": subscription.name, "gateway_payment_id": gateway_payment_id, "amount": amount},
	)

	# Renewal AI credit grant (production-readiness audit, Part 10) — the
	# SAME grant_plan_credits() call signup() makes, reused rather than
	# duplicated, keyed by this SAME shared feature_key convention. A
	# safe no-op if the plan defines no such feature. Idempotency is
	# already guaranteed one layer up: this whole function only reaches
	# here once per real gateway_payment_id (checked above), and the
	# webhook that calls it is itself deduped by gateway_event_id before
	# _record_subscription_charge() is ever invoked — a redelivered
	# webhook never re-grants.
	grant_plan_credits(
		subscription.tenant,
		subscription.product,
		subscription.plan,
		AI_CREDITS_GRANT_FEATURE_KEY,
		source="subscription_grant",
		reference=f"renewal:{gateway_payment_id}",
	)


#: Locally "open" statuses reconcile_subscriptions() bothers checking —
#: a cancelled subscription has nothing left to reconcile.
_RECONCILABLE_LOCAL_STATUSES = ("trialing", "active", "past_due", "suspended")


def reconcile_subscriptions(*, gateway_key: str = "razorpay") -> list[dict]:
	"""The recoverable-state mechanism (Part 42): for every locally 'open'
	subscription linked to Razorpay, fetches Razorpay's own current
	status and repairs local state if it has drifted — the safety net
	for a webhook Razorpay never successfully delivered, or one this app
	somehow failed to record. Applies the exact same
	_apply_subscription_status_transition() the webhook handler uses, so
	there is exactly one place the status-mapping logic lives. Registered
	as an hourly scheduled job in hooks.py (SaaS lifecycle Phase I) — the
	scheduler_events convention gap this docstring used to flag is
	closed for this function; Phase 8's reconcile_wallet() (AI credits,
	a different subsystem) remains unscheduled, out of this phase's scope."""
	gateway = _require_subscription_capable_gateway(gateway_key)
	corrections = []

	open_subscriptions = frappe.get_all(
		"QTT Product Subscription",
		filters={
			"status": ["in", _RECONCILABLE_LOCAL_STATUSES],
			"razorpay_subscription_id": ["is", "set"],
		},
		fields=["name", "razorpay_subscription_id", "status"],
	)

	for row in open_subscriptions:
		try:
			razorpay_status = gateway.fetch_subscription_status(gateway_subscription_id=row.razorpay_subscription_id)
		except Exception:
			frappe.log_error(
				title=f"reconcile_subscriptions: fetch failed for {row.razorpay_subscription_id}",
				message=frappe.get_traceback(),
			)
			continue

		target_status = _RAZORPAY_STATUS_TO_LOCAL.get(razorpay_status)
		if not target_status or target_status == row.status:
			continue

		subscription = frappe.get_doc("QTT Product Subscription", row.name)
		_apply_subscription_status_transition(
			subscription, target_status, source="reconciliation", gateway_status=razorpay_status
		)
		corrections.append({"subscription": row.name, "from": row.status, "to": target_status})

	return corrections


#: How long a "trialing" subscription with NO Razorpay linkage at all
#: (razorpay_subscription_id blank — nothing external reconcile_
#: subscriptions() above could check) is allowed to sit past its own
#: trial_end before expire_stale_trials() gives up and suspends it.
_UNLINKED_TRIAL_GRACE_DAYS = 1


def _write_free_event(subscription_name: str) -> None:
	tenant, product = frappe.db.get_value("QTT Product Subscription", subscription_name, ["tenant", "product"])
	frappe.db.set_value("QTT Tenant", tenant, "trial_ends_on", None)
	write_audit_event("subscription_free_kept_on", tenant=tenant, product=product, target_doctype="QTT Product Subscription",
					  target_name=subscription_name, metadata={"source": "scheduler.expire_stale_trials"})


def expire_stale_trials() -> list[dict]:
	"""SaaS lifecycle Phase I — trial expiration, for the ONE case
	reconcile_subscriptions() above cannot cover: a "trialing"
	subscription that was NEVER linked to Razorpay at all has no external
	state to check — there is nothing to ask "did they ever set up
	payment," because no gateway subscription exists for it. Once
	trial_end plus a short grace period has passed with no linkage, the
	safe, fail-closed default is suspended, never a silent indefinite
	free trial. A Razorpay-linked trial subscription is deliberately left
	to reconcile_subscriptions() instead, which has a REAL external
	status to check rather than guessing what "expired" should mean for
	it locally."""
	expired = []
	cutoff = add_days(today(), -_UNLINKED_TRIAL_GRACE_DAYS)
	stale = frappe.get_all(
		"QTT Product Subscription",
		filters={"status": "trialing", "trial_end": ["<", cutoff], "razorpay_subscription_id": ["is", "not set"]},
		fields=["name", "plan"],
	)
	free = set(frappe.get_all("QTT Plan", filters={"is_free": 1}, pluck="name"))
	for row in stale:
		if row.plan in free:
			# A free plan is never paused and never asked to pay (billing doc 6): its trial just ends, it stays on.
			frappe.db.set_value("QTT Product Subscription", row.name, {"status": "active", "trial_start": None, "trial_end": None})
			_write_free_event(row.name)
			continue
		try:
			subscription = frappe.get_doc("QTT Product Subscription", row.name)
			_apply_subscription_status_transition(
				subscription, "suspended", source="scheduler.expire_stale_trials", gateway_status="none"
			)
			expired.append({"subscription": row.name})
		except Exception:
			frappe.log_error(
				title=f"qtt_platform.billing.service.expire_stale_trials failed for {row.name}",
				message=frappe.get_traceback(),
			)
	return expired
