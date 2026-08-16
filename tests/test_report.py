import unittest
from agy_token_report.core import (
    calc_cost,
    format_num,
    format_num_abbr,
    get_role_category,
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
        self.assertEqual(format_num_abbr(1_500_000), "1.5M")
        self.assertEqual(format_num_abbr(45_000), "45K")
        self.assertEqual(format_num_abbr(0), "—")

    def test_role_categorization(self):
        self.assertEqual(get_role_category("Main Root Session"), "Main Orchestrator")
        self.assertEqual(get_role_category("Senior Systems Engineer (agent-dev-kenji)"), "Senior Dev")
        self.assertEqual(get_role_category("CA/DoD QA Gatekeeper"), "QA Gatekeeper")
        self.assertEqual(get_role_category("Aesthetic Product Manager"), "Product Manager")
        self.assertEqual(get_role_category("Architecture Coverage Auditor"), "Reviewer / Auditor")

if __name__ == "__main__":
    unittest.main()
