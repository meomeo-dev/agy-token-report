import unittest
import os
import tempfile
from agy_token_report.core import (
    calc_cost,
    format_num,
    format_num_abbr,
    format_4digit_compact,
    get_role_category,
    discover_accounts_and_timeline,
    load_accounts_and_projects,
    get_account_for_ts,
    generate_html_report,
    PRICE_UNCACHED,
    PRICE_CACHED,
    PRICE_OUTPUT
)

class TestAgyTokenReport(unittest.TestCase):
    def test_cost_calculation(self):
        # 1M uncached ($0.075), 1M cached ($0.01875), 1M output ($0.30)
        actual, orig, sav = calc_cost(1_000_000, 1_000_000, 1_000_000)
        self.assertAlmostEqual(actual, 0.075 + 0.01875 + 0.30, places=5)
        self.assertAlmostEqual(orig, 0.075 + 0.075 + 0.30, places=5)
        self.assertAlmostEqual(sav, 0.075 - 0.01875, places=5)

    def test_number_formatting(self):
        self.assertEqual(format_num(1234567), "1,234,567")
        self.assertEqual(format_num(0), "0")

    def test_4digit_compact_formatting(self):
        self.assertEqual(format_4digit_compact(0), "0")
        self.assertEqual(format_4digit_compact(950), "950")
        self.assertEqual(format_4digit_compact(1000), "1K")
        self.assertEqual(format_4digit_compact(1234), "1.234K")
        self.assertEqual(format_4digit_compact(12340), "12.34K")
        self.assertEqual(format_4digit_compact(123400), "123.4K")
        self.assertEqual(format_4digit_compact(1234567), "1.235M")
        self.assertEqual(format_4digit_compact(12340000), "12.34M")
        self.assertEqual(format_4digit_compact(123456789), "123.5M")
        self.assertEqual(format_4digit_compact(1234000000), "1.234B")
        self.assertEqual(format_4digit_compact(1234000000000), "1.234T")
        self.assertEqual(format_4digit_compact(-1234567), "-1.235M")

    def test_role_categorization(self):
        self.assertEqual(get_role_category("Main Root Session"), "Main Orchestrator")
        self.assertEqual(get_role_category("Senior Systems Engineer (agent-dev-kenji)"), "Senior Dev")
        self.assertEqual(get_role_category("CA/DoD QA Gatekeeper"), "QA Gatekeeper")
        self.assertEqual(get_role_category("Aesthetic Product Manager"), "Product Manager")
        self.assertEqual(get_role_category("Architecture Coverage Auditor"), "Reviewer / Auditor")

    def test_account_discovery_and_timeline(self):
        acc_info = discover_accounts_and_timeline()
        self.assertIsInstance(acc_info, dict)
        self.assertIn("active", acc_info)
        self.assertIn("accounts", acc_info)
        self.assertIn("timeline", acc_info)
        self.assertGreaterEqual(len(acc_info["accounts"]), 1)

    def test_account_timeline_lookup(self):
        timeline = [
            (1000.0, "acc1@gmail.com"),
            (2000.0, "acc2@gmail.com")
        ]
        self.assertEqual(get_account_for_ts(500.0, timeline, "default"), "acc1@gmail.com")
        self.assertEqual(get_account_for_ts(1500.0, timeline, "default"), "acc1@gmail.com")
        self.assertEqual(get_account_for_ts(2500.0, timeline, "default"), "acc2@gmail.com")
        self.assertEqual(get_account_for_ts(0.0, timeline, "default"), "default")

    def test_report_generation(self):
        with tempfile.NamedTemporaryFile(suffix=".html", delete=False) as tf:
            tmp_path = tf.name
        try:
            res = generate_html_report(output_path=tmp_path, open_browser=False)
            self.assertTrue(os.path.exists(tmp_path))
            self.assertGreater(os.path.getsize(tmp_path), 1000)
            self.assertIn("active_5h_tokens", res)
            self.assertIn("peak_5h_tokens", res)
            self.assertIn("week_tokens", res)
            self.assertIn("rolling_7d_tokens", res)
            self.assertIn("accounts", res)
            self.assertGreaterEqual(res["accounts"], 1)
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

if __name__ == "__main__":
    unittest.main()
