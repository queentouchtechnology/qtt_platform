"""
Daily AI usage report (owner, 13 Dec 2026: "daily usage report, where and why") — the DeepSeek credit was $0 from 9 to
11 Dec and posts, articles and chat replies stopped with no warning.

Every morning the owner's private Telegram gets: the balance and how long it lasts, what yesterday cost, where it went
(each QTT OS action and each n8n workflow) and why, and the AI calls that failed. Low or empty credit is said first.

  total       measured: how much the balance went down (QTT Usage Snapshot, every 30 minutes)
  where       estimated: tokens × price. QTT OS: QTT AI Usage Record. n8n: the token numbers in yesterday's runs of every
            workflow that uses DeepSeek — only the numbers are read, never the words
  not traced  the rest of the measured total (another server using the same key, or prices that changed)

Desk › QTT Ops Settings › Daily AI report: the switch, DeepSeek prices, and the last report. The warning level is
Warn when the DeepSeek balance is below (USD).

  daily()      scheduler, 09:10 India time
  build(day)   the report's text for one day (nothing sent)
"""

import json
import re
from datetime import datetime, timedelta, timezone

import frappe
from frappe.utils import get_datetime, getdate, now_datetime

SETTINGS = "QTT Ops Settings"
SNAPSHOT = "QTT Usage Snapshot"
TOP_UP = "https://platform.deepseek.com/top_up"
IST = timezone(timedelta(hours=5, minutes=30))
STALE_HOURS = 24
LIST = 8
# model | input | output — USD per 1M tokens, off-peak (api-docs.deepseek.com/quick_start/pricing, 13 Dec 2026). Peak is double.
PRICES = "deepseek-flash | 0.15 | 0.60\ndeepseek-v4-pro | 0.66 | 1.98"
# Why an n8n workflow uses AI, in plain words; a workflow not listed shows its own n8n description, else nothing.
WHY = {
	"8p8i9jXQGCRKrs17": "writes Sathish's daily LinkedIn draft: topic, post and hashtags",
	"y9F1jRCUs7Ud2rkf": "writes Gayathri's LinkedIn draft",
	"0dLxYyngcl389cd6": "answers customers on WhatsApp and the website",
	"bWzqOrEnKjl6wbar": "writes the 8 AM business report",
	"9i2C6zffzsur9tSD": "sorts replies to outreach emails",
	"CggTKf38DNm1sAJA": "sums up finished customer chats for the CRM",
	"ZXblJ1C48fxM3Aic": "writes the weekly service article",
	"88T6mjSqNEH2bVhx": "picks Gayathri's daily job matches",
	"RzH4gFPPywXYyp7G": "sorts replies to Gayathri's job applications",
	"PN6iV3Sm904T50Ol": "writes the founder article",
	"jiKq8yOc6JkrzIwP": "writes Truth of Bible articles",
	"xxREQcXcZxbX13wv": "writes the cold email drafts",
	"3AIFDy9UzEjcftNx": "plans next month's posts",
	"hNoZVqLbRZpeffk5": "drafts quotations",
}


# -- rules (no database) ------------------------------------------------------
def prices(text: str | None) -> dict[str, tuple[float, float]]:
	"""{model: (input, output)} from the Desk lines; the built-in prices when there are no usable lines."""
	out = {}
	for line in (text or "").splitlines():
		p = [x.strip() for x in line.split("|")]
		try:
			if len(p) == 3 and p[0]:
				out[p[0].lower()] = (float(p[1]), float(p[2]))
		except ValueError:
			continue
	return out or prices(PRICES)


def is_peak(at: datetime) -> bool:
	"""DeepSeek charges double 01:00–04:00 and 06:00–10:00 UTC, Monday to Friday (Chinese holidays aren't known here)."""
	u = at.astimezone(timezone.utc)
	return u.weekday() < 5 and (1 <= u.hour < 4 or 6 <= u.hour < 10)


def cost(model: str | None, tokens_in: int, tokens_out: int, at: datetime, table: dict) -> float:
	m = (model or "").lower()
	row = table.get(m) or next((v for k, v in table.items() if ("pro" in m) == ("pro" in k)), None) or next(iter(table.values()))
	return (row[0] * tokens_in + row[1] * tokens_out) / 1_000_000 * (2 if is_peak(at) else 1)


def _uses(x, out: list) -> list:
	"""Every token count in one node's output: DeepSeek's own answer, or n8n's chat model node."""
	if isinstance(x, dict):
		if isinstance(x.get("prompt_tokens"), int) and isinstance(x.get("completion_tokens"), int):
			out.append((x["prompt_tokens"], x["completion_tokens"]))
			return out
		t = x.get("tokenUsage") or x.get("tokenUsageEstimate")
		if isinstance(t, dict) and isinstance(t.get("promptTokens"), int):
			out.append((t["promptTokens"], int(t.get("completionTokens") or 0)))
		for v in x.values():
			_uses(v, out)
	elif isinstance(x, list):
		for v in x:
			_uses(v, out)
	return out


def node_model(node: dict) -> str:
	found = re.search(r"deepseek-(?!chat/|api)[\w.\-]*\w", json.dumps(node.get("parameters") or {}).lower())
	return found.group(0) if found else "deepseek-flash"


def is_deepseek(node: dict) -> bool:
	return "deepseek" in json.dumps({k: node.get(k) for k in ("type", "parameters", "credentials")}).lower()


def run_calls(execution: dict, nodes: list[dict]) -> list[dict]:
	"""The DeepSeek calls of one n8n run: model, tokens, when, and whether it failed."""
	ai = {n["name"]: n for n in nodes if not n.get("disabled") and is_deepseek(n)}
	data = ((execution.get("data") or {}).get("resultData") or {}).get("runData") or {}
	out = []
	for name, runs in data.items():
		if name not in ai:
			continue
		model, good, bad = node_model(ai[name]), [], None
		for r in runs or []:
			at = datetime.fromtimestamp((r.get("startTime") or 0) / 1000, timezone.utc)
			uses = _uses(r.get("data"), [])
			good += [{"model": model, "in": i, "out": o, "at": at, "failed": False} for i, o in uses]
			if r.get("error") and not uses:
				bad = {"model": model, "in": 0, "out": 0, "at": at, "failed": True}
		out += good or ([bad] if bad else [])  # a retry that worked is not a failure
	return out


def add_up(label: str, why: str, calls: list[dict], table: dict) -> dict:
	good = [c for c in calls if not c["failed"]]
	usd = sum(cost(c["model"], c["in"], c["out"], c["at"], table) for c in good)
	notes = []
	if good:
		if any("pro" in c["model"] for c in good):
			notes.append("uses the costlier Pro model")
		if any(is_peak(c["at"]) for c in good):
			notes.append("ran in DeepSeek's double-price hours")
		if sum(c["in"] for c in good) / len(good) > 20000:
			notes.append(f"sends a lot of text each time (about {round(sum(c['in'] for c in good) / len(good) / 1000)},000 tokens)")
	return {"label": label, "why": why, "usd": usd, "calls": len(good), "failed": len(calls) - len(good), "notes": notes}


def money(v: float) -> str:
	return "under $0.01" if 0 < v < 0.005 else f"${max(v, 0):.2f}"


def write(*, day, balance, limit: float, spent, usual: float, rows: list[dict], n8n_error: str | None = None) -> str:
	lines = []
	if balance is None:
		lines.append("⚠️ The DeepSeek balance could not be read. Please check it.")
	elif balance <= 0:
		lines.append("🔴 DeepSeek credit is used up. AI posts, articles and chat replies have stopped.")
	elif balance < limit:
		lines.append("🟠 DeepSeek credit is low. Please top up.")
	if lines:
		lines += [f"Top up: {TOP_UP}", ""]
	lines.append(f"🤖 AI usage — {day.strftime('%a %d %b')}")
	if balance is not None and balance > 0:
		left = int(balance / usual) if usual > 0 else None
		lines.append(f"Balance: ${balance:.2f}" + ("" if left is None else " · less than a day left" if left < 1 else
					 f" · about {left} day{'' if left == 1 else 's'} left"))
	if spent is not None:
		lines.append(f"Used: {money(spent)}" + (f" (a usual day: {money(usual)})" if usual > 0 else ""))
	used = sorted((r for r in rows if r["calls"]), key=lambda r: -r["usd"])
	lines += ["", "Where and why (estimated):" if used else "No AI calls found for this day."]
	for n, r in enumerate(used[:LIST], 1):
		lines.append(f"{n}. {r['label']} — {money(r['usd'])}, {r['calls']} AI call{'' if r['calls'] == 1 else 's'}")
		if r["why"]:
			lines.append(f"   Why: {r['why']}")
		if r["notes"]:
			lines.append(f"   Note: {'; '.join(r['notes'])}")
	if len(used) > LIST:
		lines.append(f"…and {len(used) - LIST} more: {money(sum(r['usd'] for r in used[LIST:]))}")
	rest = (spent or 0) - sum(r["usd"] for r in rows)
	if rest >= 0.01:
		lines.append(f"Not traced: {money(rest)}")
	failed = [r for r in rows if r["failed"]]
	if failed:
		lines += ["", "❌ AI calls that failed:"] + [f"• {r['label']}: {r['failed']}" for r in failed]
	if n8n_error:
		lines += ["", f"⚠️ n8n could not be read, so its use is missing here ({n8n_error})."]
	return "\n".join(lines)[:4000]


# -- the numbers --------------------------------------------------------------
def _balance(day) -> tuple[float | None, float | None, float]:
	"""(newest balance, what `day` cost, what a usual day costs over two weeks) — None when it can't be read."""
	from qtt_platform.api.usage_dashboard import deepseek_daily_spend

	now = now_datetime()
	points = []
	for r in frappe.get_all(SNAPSHOT, filters={"taken_at": [">", now - timedelta(days=15)]}, fields=["taken_at", "data"],
							order_by="taken_at asc", page_length=2000):
		ds = json.loads(r.data or "{}").get("deepseek") or {}
		if ds.get("balance") is not None:
			points.append((str(r.taken_at), float(ds["balance"])))
	if not points:
		return None, None, 0.0
	by_day = {d["date"]: d["spent"] for d in deepseek_daily_spend(points)}
	full = [v for d, v in by_day.items() if d != str(getdate(now))]
	usual = sum(full) / len(full) if full else 0.0  # days with no spending (e.g. no credit) are left out
	fresh = now - get_datetime(points[-1][0]) <= timedelta(hours=STALE_HOURS)
	seen = any(p[0][:10] == str(day) for p in points)
	return (points[-1][1] if fresh else None), (by_day.get(str(day), 0.0) if seen else None), usual


def _qtt_rows(day, table: dict) -> list[dict]:
	"""QTT OS's own AI calls (the site's clock is India time)."""
	labels = dict(frappe.get_all("QTT AI Action", fields=["name", "label"], as_list=True))
	groups: dict[str, list] = {}
	for r in frappe.get_all("QTT AI Usage Record", filters={"provider": "deepseek", "creation": ["between", [f"{day} 00:00:00", f"{day} 23:59:59.999999"]]},
							fields=["action", "feature", "model", "input_tokens", "output_tokens", "status", "creation"], limit=0):
		groups.setdefault(r.action or r.feature or "unknown", []).append({
			"model": r.model or "", "in": r.input_tokens or 0, "out": r.output_tokens or 0, "at": get_datetime(r.creation).replace(tzinfo=IST),
			"failed": r.status != "success"})
	out = []
	for code, calls in groups.items():
		app, _, why = (labels.get(code) or code).partition(" — ")
		out.append(add_up(f"QTT OS: {app}", why, calls, table))
	return out


def _n8n_rows(day, table: dict) -> list[dict]:
	from qtt_platform.marketing.n8n import N8nClient, N8nError

	s = frappe.get_single("QTT Marketing Settings")
	client = N8nClient(s.n8n_url, s.get_password("n8n_api_key", raise_exception=False) or "")
	start = datetime(day.year, day.month, day.day, tzinfo=IST)
	end = start + timedelta(days=1)
	out = []
	for w in client.workflows():
		nodes = w.get("nodes") or []
		if not any(is_deepseek(n) for n in nodes if not n.get("disabled")):
			continue
		runs = {e["id"]: e for status in (None, "waiting") for e in client.executions(workflow_id=w["id"], status=status, limit=250)}
		calls = []
		for e in runs.values():
			at = datetime.fromisoformat(e["startedAt"].replace("Z", "+00:00")) if e.get("startedAt") else None
			if not at or not start <= at < end:
				continue
			try:
				full = client._request("GET", f"/executions/{e['id']}", params={"includeData": "true"})
			except N8nError:  # a run deleted meanwhile
				continue
			calls += run_calls(full, nodes)
		if calls:
			out.append(add_up(f"n8n: {w['name']}", WHY.get(w["id"]) or (w.get("description") or "")[:120], calls, table))
	return out


def build(day=None) -> str:
	day = getdate(day) if day else getdate(now_datetime() - timedelta(days=1))
	settings = frappe.get_single(SETTINGS)
	table = prices(settings.get("deepseek_prices"))
	balance, spent, usual = _balance(day)
	rows, error = _qtt_rows(day, table), None
	try:
		rows += _n8n_rows(day, table)
	except Exception as e:
		frappe.log_error(title="Daily AI report: n8n not read")
		error = type(e).__name__
	return write(day=day, balance=balance, limit=float(settings.get("deepseek_low_balance") or 2), spent=spent, usual=usual, rows=rows, n8n_error=error)


def daily() -> None:
	from qtt_platform.project_reminders import _send

	if not frappe.db.get_single_value(SETTINGS, "ai_daily_report"):
		return
	text = build()
	frappe.db.set_single_value(SETTINGS, {"ai_report_text": text, "ai_report_at": now_datetime()}, update_modified=False)
	frappe.db.commit()
	if not _send(text):
		frappe.log_error(title="Daily AI report not sent", message="Telegram did not accept it (QTT Ops Settings › Owner's private Telegram chat).")
