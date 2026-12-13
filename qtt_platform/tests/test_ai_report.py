import unittest
from datetime import date, datetime, timezone

from qtt_platform.ai_report import PRICES, add_up, cost, is_peak, node_model, prices, run_calls, write

SAT = datetime(2026, 12, 12, 1, 0, tzinfo=timezone.utc)
MON = datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc)
T = prices(PRICES)


def row(**k):
	return {"label": "n8n: X", "why": "writes a post", "usd": 0.06, "calls": 3, "failed": 0, "notes": [], **k}


class TestAiReport(unittest.TestCase):
	def test_prices(self):
		self.assertEqual(prices("a | 1 | 2\nbad\nb | x | 1"), {"a": (1.0, 2.0)})
		self.assertEqual(prices(""), T)

	def test_peak(self):
		self.assertFalse(is_peak(SAT))
		self.assertTrue(is_peak(MON))
		self.assertFalse(is_peak(datetime(2026, 12, 14, 0, 59, tzinfo=timezone.utc)))
		self.assertFalse(is_peak(datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)))

	def test_cost(self):
		self.assertAlmostEqual(cost("deepseek-v4-pro", 0, 1_000_000, SAT, T), 1.98)
		self.assertAlmostEqual(cost("deepseek-v4-pro", 0, 1_000_000, MON, T), 3.96)
		self.assertAlmostEqual(cost("deepseek-chat", 1_000_000, 0, SAT, T), 0.15)

	def test_model(self):
		self.assertEqual(node_model({"parameters": {"url": "https://api.deepseek.com/chat/completions", "jsonBody": "{model: 'deepseek-chat', x: 1}"}}), "deepseek-chat")
		self.assertEqual(node_model({"parameters": {"model": "deepseek-v4-pro"}}), "deepseek-v4-pro")

	def test_run_calls(self):
		nodes = [{"name": "M", "type": "x.lmChatDeepSeek", "parameters": {"model": "deepseek-v4-pro"}}, {"name": "H", "type": "http", "parameters": {"u": "api.deepseek.com"}},
				 {"name": "O", "type": "openai", "parameters": {}}]
		ms = int(SAT.timestamp() * 1000)
		data = {"M": [{"startTime": ms, "data": {"ai_languageModel": [[{"json": {"tokenUsage": {"promptTokens": 5, "completionTokens": 7, "totalTokens": 12}}}]]}}],
				"H": [{"startTime": ms, "data": {"main": [[{"json": {"usage": {"prompt_tokens": 1, "completion_tokens": 2}}}]]}}, {"startTime": ms, "error": {"message": "no credit"}}],
				"O": [{"startTime": ms, "data": {"main": [[{"json": {"usage": {"prompt_tokens": 9, "completion_tokens": 9}}}]]}}]}
		c = run_calls({"data": {"resultData": {"runData": data}}}, nodes)
		self.assertEqual([(x["in"], x["out"], x["failed"]) for x in c], [(5, 7, False), (1, 2, False)])
		del data["H"][0]
		c = run_calls({"data": {"resultData": {"runData": data}}}, nodes)
		r = add_up("n8n: A", "w", c, T)
		self.assertEqual((r["calls"], r["failed"]), (1, 1))
		self.assertIn("uses the costlier Pro model", r["notes"])

	def test_words(self):
		d = date(2026, 12, 12)
		fine = write(day=d, balance=4.88, limit=2, spent=0.07, usual=0.05, rows=[row()])
		self.assertTrue(fine.startswith("🤖 AI usage — Sat 12 Dec"))
		self.assertIn("about 97 days left", fine)
		self.assertIn("Why: writes a post", fine)
		self.assertIn("Not traced: $0.01", fine)
		self.assertIn("credit is low", write(day=d, balance=1.5, limit=2, spent=0, usual=0.05, rows=[]))
		self.assertIn("used up", write(day=d, balance=-0.0, limit=2, spent=0, usual=0.05, rows=[row(calls=0, usd=0, failed=9)]))
		none = write(day=d, balance=None, limit=2, spent=None, usual=0, rows=[], n8n_error="N8nError")
		self.assertIn("could not be read", none)
		self.assertNotIn("Used:", none)
