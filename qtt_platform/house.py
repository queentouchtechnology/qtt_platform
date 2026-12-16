"""
The house gate: Queen Touch Technology's own workspace uses every QTT OS
product through one gate. Other businesses keep the subscription gate.

Desk › QTT Tenant › "House workspace" (System Manager only). When it's on:
  - every active product is open: a subscription that never expires
    (active, no trial, period to 2099) and the owner's access to it;
  - every feature is at its best and every counted limit is unlimited
    (entitlement engine);
  - trials never expire and Razorpay reconciliation leaves it alone;
  - Managed Services ordered by the house are not charged.
New products join automatically (after every migrate).

Rules (pure, tested): qtt_platform.house_logic.
"""

import frappe

from qtt_platform import house_logic

SUB = "QTT Product Subscription"


def is_house(tenant: str | None) -> bool:
	if not tenant:
		return False
	cache = getattr(frappe.local, "qtt_house", None)  # per request (frappe.local is a werkzeug Local: no __dict__)
	if cache is None:
		cache = frappe.local.qtt_house = {}
	if tenant not in cache:
		cache[tenant] = bool(frappe.db.get_value("QTT Tenant", tenant, "is_house"))
	return cache[tenant]


#: The one plan for all 8 apps (PROJ-0024 task 4) — the only subscription that is still billed.
ONE_PLAN_PRODUCT = "QTT_OS"


def all_included() -> bool:
	"""Desk › QTT App Settings › "Every business gets all 8 apps" (on since 14 Nov 2026): every business has every
	app and service at no charge — free until a free-use limit, then the one plan (PROJ-0024)."""
	cache = getattr(frappe.local, "qtt_all_included", None)
	if cache is None:
		try:
			v = frappe.db.get_single_value("QTT App Settings", "all_apps_included")
		except Exception:
			v = None
		cache = frappe.local.qtt_all_included = bool(1 if v is None else v)
	return cache


def own_plans(product: str | None) -> bool:
	"""QTT Product › "Billed by its own plans" (off unless switched on): this product's businesses pay by its own plans,
	whatever all_included() says. QuizMaster schools, 13 Dec 2026 (HOUSE-01)."""
	if not product:
		return False
	cache = getattr(frappe.local, "qtt_own_plans", None)
	if cache is None:
		cache = frappe.local.qtt_own_plans = {}
	if product not in cache:
		try:
			cache[product] = bool(frappe.db.get_value("QTT Product", product, "own_plans"))
		except Exception:  # before the migrate that adds the field
			cache[product] = False
	return cache[product]


def included(tenant: str | None, product: str | None = None) -> bool:
	"""Everything included at no charge: QTT's own workspaces, and — with all_included() — every business (the free-use
	limits and the one plan are the only gate; qtt_platform.api.free_use). Pass `product` when the question is about one
	product: one billed by its own plans isn't included, except for the house."""
	return bool(tenant) and (is_house(tenant) or (all_included() and not own_plans(product)))


def _open_products(tenant: str) -> list[str]:
	"""The active products this business gets at no charge."""
	names = frappe.get_all("QTT Product", filters={"status": "active", "name": ["!=", ONE_PLAN_PRODUCT]}, pluck="name")
	return [p for p in names if is_house(tenant) or not own_plans(p)]


def house_tenants() -> list[str]:
	if not frappe.db.has_column("QTT Tenant", "is_house"):
		return []
	return frappe.get_all("QTT Tenant", filters={"is_house": 1}, pluck="name")


def limits(tenant: str) -> list[dict]:
	"""Desk › QTT Tenant › House limits (empty: everything, no limits)."""
	return frappe.get_all("QTT House Limit", filters={"parent": tenant, "parenttype": "QTT Tenant"},
						  fields=["product", "limit_key", "limit_value"]) if frappe.db.table_exists("QTT House Limit") else []


def entitlements(product: str, tenant: str | None = None) -> dict:
	"""The house's features for a product: everything, unlimited — except the limits set for this house in Desk."""
	from qtt_platform.exceptions import FeatureNotConfigured
	from qtt_platform.usage.registry import get_usage_resolver

	plans = frappe.get_all("QTT Plan", filters={"product": product}, pluck="name")
	rows = frappe.get_all("QTT Plan Feature", filters={"parent": ["in", plans or [""]], "parenttype": "QTT Plan"},
						  fields=["feature_key", "limit_value"])
	counted = set()
	for key in {r.feature_key for r in rows if r.feature_key}:
		try:
			get_usage_resolver(product, key)
			counted.add(key)
		except FeatureNotConfigured:
			pass
	features = house_logic.house_features(rows, counted)
	return house_logic.apply_limits(features, limits(tenant), product) if tenant else features


def _house_plan(product: str) -> str | None:
	"""The app's one internal entry (qtt_platform.app_plans — only a label; features come from entitlements())."""
	from qtt_platform import app_plans

	return app_plans.plan_for(product)


def ensure_house(tenant: str) -> list[str]:
	"""Opens every active product for the house workspace. Safe to run again. Returns what changed."""
	from qtt_platform.api.saas_admin import _grant_owner_initial_role
	from qtt_platform.audit import write_audit_event
	from qtt_platform.subscription import service as subscription_service
	from qtt_platform.subscription.service import OPEN_SUBSCRIPTION_STATUSES

	changed = []
	t = frappe.db.get_value("QTT Tenant", tenant, ["status", "trial_ends_on"], as_dict=True)
	if t and (t.status != "active" or t.trial_ends_on) and t.status in ("active", "trial"):
		frappe.db.set_value("QTT Tenant", tenant, {"status": "active", "trial_ends_on": None})
		changed.append("workspace active")
	for product in _open_products(tenant):
		sub = subscription_service.get_current_subscription(tenant, product)
		if not sub or sub.status not in OPEN_SUBSCRIPTION_STATUSES:
			plan = _house_plan(product)
			if not plan:
				continue
			# One product failing (e.g. its workspace set-up) never stops the products after it, and leaves no
			# subscription behind without its pointer — the next run would add yet another one.
			frappe.db.savepoint("house_product")
			try:
				sub = subscription_service.create_subscription(tenant, product, plan)
			except Exception:
				frappe.db.rollback(save_point="house_product")
				frappe.log_error(title=f"qtt_platform.house: {product} for {tenant}")
				continue
			changed.append(f"{product}: added")
		if sub.status != "active" or sub.trial_end or str(sub.current_period_end) != house_logic.HOUSE_PERIOD_END:
			before = sub.status
			sub.save(ignore_permissions=True)  # keep_open() sets it always-on
			write_audit_event("subscription_house", tenant=tenant, product=product, target_doctype=SUB, target_name=sub.name,
							  metadata={"from": before, "to": "active", "source": "house"})
			changed.append(f"{product}: always on")
		granted = _grant_owner_initial_role(tenant, product)
		if granted:
			changed.append(f"{product}: {granted}")
	return changed


def included_tenants() -> list[str]:
	"""Every business that gets all apps: the house, and with all_included() every active business."""
	if not all_included():
		return house_tenants()
	return frappe.get_all("QTT Tenant", filters={"status": ["in", ["active", "trial"]]}, pluck="name")


def ensure_included(tenant: str) -> list[str]:
	"""Opens any app the business doesn't have yet (always on, no invoice) — on opening the app. Cheap when nothing
	is missing."""
	if not included(tenant):
		return []
	from qtt_platform.subscription.service import OPEN_SUBSCRIPTION_STATUSES

	products = set(_open_products(tenant))
	have = set(frappe.get_all(SUB, filters={"tenant": tenant, "status": ["in", list(OPEN_SUBSCRIPTION_STATUSES)]}, pluck="product"))
	changed = ensure_house(tenant) if products - have else []
	# …and each app's own workspace (ERP, HR): one that's missing is set up now (hook `qtt_ensure_workspace`: (tenant) -> bool)
	for path in frappe.get_hooks("qtt_ensure_workspace") or []:
		try:
			if frappe.get_attr(path)(tenant):
				changed.append(f"{path.split('.')[0]}: workspace started")
		except Exception:
			frappe.log_error(title=f"qtt_platform.house: {path} for {tenant}")
	return changed


def ensure_all() -> None:
	"""after_migrate: new products join every business that gets everything (the house; all, since PROJ-0024)."""
	for tenant in included_tenants():
		try:
			ensure_house(tenant)
		except Exception:
			frappe.log_error(title=f"qtt_platform.house: ensure_house failed for {tenant}")


def keep_open(doc, method=None) -> None:
	"""doc_events: QTT Product Subscription validate — a house subscription is always on,
	whichever path writes it (signup, QTT Admin, plan change, trial / Razorpay jobs).
	Cancelling stays possible: that's a deliberate choice by QTT staff."""
	if doc.status == "cancelled" or doc.product == ONE_PLAN_PRODUCT or not included(doc.tenant, doc.product):
		return
	doc.status = "active"
	doc.trial_start = doc.trial_end = None
	doc.current_period_end = house_logic.HOUSE_PERIOD_END
	doc.cancel_at_period_end = 0


def on_tenant_update(doc, method=None) -> None:
	"""doc_events: QTT Tenant on_update — switching "House workspace" on opens everything."""
	frappe.local.qtt_house = {}  # forget this request's cached answer
	if doc.get("is_house") and (doc.has_value_changed("is_house") or doc.status != "active"):
		ensure_house(doc.name)


def start_own_plans(product: str, trial_days: int | None = None, dry_run: int = 1) -> dict:
	"""Switches a product to its own plans and puts the businesses already on it right. Run by hand on a site, once:

	    bench --site <site> execute qtt_platform.house.start_own_plans --kwargs "{'product': 'QMP_LMS'}"              (shows)
	    bench --site <site> execute qtt_platform.house.start_own_plans --kwargs "{'product': 'QMP_LMS', 'dry_run': 0}" (does)

	Every subscription keep_open() had made endless ("active" to 2099) starts a fresh trial of `trial_days` (else its
	plan's own trial, else 7 days). A business that uses the product (someone has access) without a subscription gets one
	on the cheapest public plan. House workspaces, cancelled subscriptions and ones with a real end date stay as they are.
	Nobody is told: tell the businesses first."""
	from qtt_platform.audit import write_audit_event
	from qtt_platform.subscription import service as subscription_service

	dry = bool(int(dry_run))
	if not frappe.db.exists("QTT Product", product) or product == ONE_PLAN_PRODUCT:
		frappe.throw("No such product with its own plans.")
	plans = frappe.get_all("QTT Plan", filters={"product": product, "is_public": 1}, fields=["name", "plan_code", "trial_days", "is_free"],
						   order_by="base_price asc")
	if not plans:
		frappe.throw("This product has no public plan to bill by.")
	if not dry:
		frappe.db.set_value("QTT Product", product, "own_plans", 1)
		frappe.local.qtt_own_plans = {}
	out = []
	users = set(frappe.get_all("QTT Product Access", filters={"product": product, "status": "active"}, pluck="tenant"))
	pointers = dict(frappe.get_all("QTT Tenant Product Subscription Pointer", filters={"product": product},
								   fields=["tenant", "current_subscription"], as_list=True))
	# Pointers left behind by deleted businesses or subscriptions (live site, 13 Dec 2026) count as none
	pointers = {t: sub for t, sub in pointers.items() if sub and frappe.db.exists(SUB, sub)}
	tenants = set(frappe.get_all("QTT Tenant", pluck="name"))
	for tenant in sorted((users | set(pointers)) & tenants):
		if is_house(tenant):
			continue
		name = frappe.db.get_value("QTT Tenant", tenant, "tenant_name")
		if tenant not in pointers:
			out.append({"tenant": tenant, "name": name, "change": "new subscription on the cheapest plan"})
			if not dry:
				subscription_service.create_subscription(tenant, product, plans[0].name)
			continue
		sub = frappe.get_doc(SUB, pointers[tenant])
		if sub.status == "cancelled" or str(sub.current_period_end) != house_logic.HOUSE_PERIOD_END:
			continue
		if sub.razorpay_subscription_id:  # already paying through the gateway: its next charge sets the real period
			end = frappe.utils.add_days(frappe.utils.today(), 30)
			out.append({"tenant": tenant, "name": name, "subscription": sub.name, "change": f"paying online: kept on, period to {end}"})
			if not dry:
				sub.update({"current_period_start": frappe.utils.today(), "current_period_end": end})
				sub.save(ignore_permissions=True)
			continue
		plan = frappe.db.get_value("QTT Plan", sub.plan, ["plan_code", "trial_days", "is_free", "is_public"], as_dict=True)
		moved = None
		if not plan.is_public:  # on a plan that's closed now: the cheapest open plan (billing doc 5.4)
			moved, plan = plans[0], plans[0]
		start = frappe.utils.today()
		if plan.is_free:  # free for life: on now, no trial, nothing to pay (billing doc 6)
			end = frappe.utils.add_days(start, 30)
			values = {"status": "active", "trial_start": None, "trial_end": None}
			change = "free plan, on"
		else:
			end = frappe.utils.add_days(start, int(trial_days or plan.trial_days or 7))
			values = {"status": "trialing", "trial_start": start, "trial_end": end}
			change = f"trial to {end}"
		if moved:
			change = f"moved from the closed plan {sub.plan} to {moved.plan_code}: {change}"
		out.append({"tenant": tenant, "name": name, "subscription": sub.name, "change": change})
		if dry:
			continue
		if moved:
			sub = subscription_service.change_plan(tenant, product, moved.name)
		sub.update({**values, "current_period_start": start, "current_period_end": end})
		sub.save(ignore_permissions=True)
		frappe.db.set_value("QTT Tenant", tenant, "trial_ends_on", values["trial_end"])
		write_audit_event("subscription_own_plan_started", tenant=tenant, product=product, target_doctype=SUB, target_name=sub.name,
						  metadata={"trial_end": str(values["trial_end"] or ""), "plan": sub.plan, "source": "house.start_own_plans"})
	if not dry:
		frappe.db.commit()
	return {"product": product, "dry_run": dry, "businesses": out}
